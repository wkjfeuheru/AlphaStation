"""Execute queued turns using per-process Redis consumers and fenced PG claims."""
from finance_multiagent.composition.agents import initialize
initialize()
import json
import logging
import os
import socket
import signal
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from redis.exceptions import RedisError, ResponseError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from finance_multiagent.application.runtime import checkpointer
from finance_multiagent.infrastructure.persistence.models.models import AuditLog
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.accounts.access import network_admin
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.application.sources.connectors import ensure_builtins
from finance_multiagent.infrastructure.events import outbox as _outbox  # noqa: F401
from finance_multiagent.shared.clock import now
from finance_multiagent.application.conversations.runner import claim_turn
from finance_multiagent.application.conversations.runner import execute_turn
from finance_multiagent.application.conversations.runner import requeue_stale
from finance_multiagent.application.conversations.queue import LEASE

log = logging.getLogger(__name__)


def main():
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    pulse = Path("/tmp/worker-ready")
    slots = max(1, int(os.getenv("FMA_WORKER_TURN_SLOTS", "8")))
    consumer = f"{socket.gethostname()}-{uuid.uuid4().hex}"
    background = []

    def start_background(*args, **kwargs):
        thread = threading.Thread(*args, **kwargs)
        thread.start()
        background.append(thread)

    try:
        # Concurrent index creation must finish before a turn holds a database snapshot.
        checkpointer()
        from finance_multiagent.application.research.task_worker import serve
        from finance_multiagent.application.research.root_worker import serve as serve_roots
        from finance_multiagent.application.automations.worker import serve as serve_automations
        start_background(target=serve_automations, args=(stopping,), name="scheduled-run-sync", daemon=True)
        start_background(target=serve,args=(stopping,),name="plan-scheduler",daemon=True)
        start_background(target=serve_roots,args=(stopping,),name='root-scheduler',daemon=True)
        from finance_multiagent.application.workspaces.worker import serve as serve_knowledge
        start_background(target=serve_knowledge,args=(stopping,),name="knowledge-worker",daemon=True)
        from finance_multiagent.application.delivery.results.exports import serve as serve_exports
        start_background(target=serve_exports, args=(stopping,), name="export-worker", daemon=True)
        from finance_multiagent.application.workspaces.cleanup import serve as serve_cleanup
        start_background(target=serve_cleanup,args=(stopping,),name="storage-cleanup",daemon=True)
        from finance_multiagent.application.operations import retention
        start_background(target=retention.serve, args=(stopping,), name="retention", daemon=True)
        critical_threads = tuple(background)
        bootstrapped = False
        next_metrics = 0.0
        alerts = set()
        next_scan = time.monotonic()
        with redis_client() as client, ThreadPoolExecutor(max_workers=slots, thread_name_prefix="turn") as pool:
            active = {}
            connected = False
            pending_cursor = "0-0"
            while not stopping.is_set():
                try:
                    if not connected:
                        for stream in ("job:etl", "job:factor", "job:backtest", "turn:run"):
                            try:
                                client.xgroup_create(stream, "job-workers" if stream.startswith("job:") else "turn-workers",
                                                     id="0", mkstream=True)
                            except ResponseError as error:
                                if not str(error).startswith("BUSYGROUP"):
                                    raise
                        print(json.dumps({"event": "worker.ready", "streams": ["job:etl", "job:factor", "job:backtest", "turn:run"]}), flush=True)
                        connected = True
                        pulse.touch()
                        _drain(client, "0", pool, active, consumer, slots)
                    pulse.touch()
                    if time.monotonic() >= next_scan:
                        with session_factory()() as session:
                            requeue_stale(session, client)
                            from finance_multiagent.infrastructure.events.outbox import drain

                            drain(session)
                            try:
                                from finance_multiagent.application.operations.model_budget import release_unknown

                                release_unknown(session)
                                session.commit()
                            except Exception:
                                session.rollback()
                                log.exception("Unknown budget reservation cleanup failed")
                        pending_cursor = _recover_pending(client, pool, active, consumer, slots, pending_cursor)
                        next_scan = time.monotonic() + 2
                    if time.monotonic() >= next_metrics:
                        from finance_multiagent.application.operations.monitor import report
                        next_metrics = time.monotonic()+60
                        with session_factory()() as db:
                            alerts=report(db,alerts)
                    _drain(client, ">", pool, active, consumer, slots)
                    client.ping()
                    pulse.touch()
                    if not stopping.is_set() and any(not t.is_alive() for t in critical_threads):
                        raise RuntimeError("Background worker stopped unexpectedly")
                    if not bootstrapped:
                        bootstrapped = True
                        start_background(target=_bootstrap_connectors, daemon=True)
                except (RedisError, SQLAlchemyError):
                    if connected or pulse.exists():
                        print('{"event":"worker.redis_unavailable"}', flush=True)
                    connected = False
                    pulse.unlink(missing_ok=True)
                stopping.wait(0.2)
    finally:
        stopping.set()
        for thread in background:
            thread.join()
        pulse.unlink(missing_ok=True)
        from finance_multiagent.composition import close_services
        close_services()


def _bootstrap_connectors():
    try:
        with session_factory()() as session:
            ensure_builtins(session)
    except Exception:
        print('{"event":"worker.connectors_unready"}', flush=True)


def _recover_pending(client, pool, active, consumer, slots, cursor):
    capacity = slots - len(active)
    if capacity <= 0:
        return cursor
    next_cursor, entries, *_ = client.xautoclaim(
        "turn:run", "turn-workers", consumer, int(LEASE.total_seconds() * 1000), cursor, count=capacity)
    for ident, fields in entries:
        if ident not in active:
            active[ident] = pool.submit(_run_one, fields)
    return next_cursor


def _drain(client, start, pool, active, consumer, slots):
    """Read pending ids once, or one batch of new messages. An empty group entry is not work."""
    for ident, future in list(active.items()):
        if future.done():
            if future.exception() is not None:
                print('{"event":"worker.turn_failed"}', flush=True)
            client.xack("turn:run", "turn-workers", ident)
            del active[ident]
    capacity = slots - len(active)
    if not capacity:
        return
    options = {"count":capacity}
    if start != "0":
        options["block"]=100
    for _, entries in client.xreadgroup("turn-workers",consumer,{"turn:run":start},**options) or []:
        for ident, fields in entries:
            if ident not in active:
                active[ident]=pool.submit(_run_one,fields)


def _pulse_while(done, turn_id, token):
    path = Path("/tmp/worker-ready")
    while not done.wait(3):
        path.touch()
        try:
            with session_factory()() as session:
                stamp = now()
                result = session.execute(update(Turn).where(
                    Turn.id == turn_id, Turn.status == "running", Turn.lease_token == token,
                    Turn.heartbeat_at > stamp - LEASE,
                ).values(heartbeat_at=stamp))
                session.commit()
                if not result.rowcount:
                    return
        except SQLAlchemyError:
            continue


def turn_actor(session, turn):
    raw = turn.input_json.get("initiator_id")
    try:
        if raw is None:
            # Older submissions carry the authenticated actor in their durable audit entry.
            public = session.scalar(select(AuditLog.actor_id).where(
                AuditLog.workspace_id == turn.workspace_id, AuditLog.target_type == "turn",
                AuditLog.target_id == turn.id, AuditLog.action == "turn.submit").limit(1))
            ident = decode_id("us", public) if public else None
        else:
            ident = uuid.UUID(str(raw))
    except (ValueError, AttributeError):
        ident = None
    user = session.get(User, ident) if ident else None
    workspace = session.get(Workspace, turn.workspace_id)
    if not (workspace and workspace.status == "active" and user and user.status == "active"
            and (workspace.owner_id == user.id or network_admin(user))):
        raise DomainError("permission_denied", "回合发起人缺少当前工作区的执行权限")
    return ident


def _run_one(fields):
    raw = fields.get("turn_id") or fields.get(b"turn_id")
    if isinstance(raw, bytes):
        raw = raw.decode()
    if not raw:
        return
    done = Event()
    heartbeat = None
    try:
        with session_factory()() as session:
            token = uuid.uuid4()
            claimed = claim_turn(session, uuid.UUID(raw), token)
            if claimed:
                turn = session.get(Turn, claimed)
                if turn is None:
                    return
                heartbeat = threading.Thread(target=_pulse_while, args=(done, claimed, token), daemon=True)
                heartbeat.start()
                try:
                    initiator = turn_actor(session, turn)
                except DomainError as exc:
                    from finance_multiagent.application.conversations.runner import _terminal
                    _terminal(session, turn, "failed", exc.message, exc.code, token)
                    return
                marker = actor_id.set(initiator)
                try:
                    from finance_multiagent.infrastructure.events.tracing import span
                    with span("turn.execute",turn.input_json.get("trace_context"),turn_id=str(claimed)):
                        execute_turn(session, claimed, token)
                finally:
                    actor_id.reset(marker)
    finally:
        done.set()
        if heartbeat is not None:
            heartbeat.join()


if __name__ == "__main__":
    main()
