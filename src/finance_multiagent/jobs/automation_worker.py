import logging
import socket
import time
from threading import Event, Thread
from uuid import UUID, uuid4

from redis.exceptions import RedisError, ResponseError
from sqlalchemy.exc import SQLAlchemyError

from finance_multiagent.db.session import session_factory
from ..core.domain import DomainError
from ..core.infra import redis_client
from finance_multiagent.services import automation_runs as runs
from finance_multiagent.services.auth import actor_id

log = logging.getLogger(__name__)
GROUP = "automation-workers"


def _heartbeat(done, lease):
    while not done.wait(10):
        try:
            with session_factory()() as session:
                if not runs.renew(session, lease):
                    return
        except SQLAlchemyError:
            log.exception("Automation heartbeat failed for %s", lease.id)


def execute(ident):
    from finance_multiagent.services.automation_rules import evaluate_rule

    factory = session_factory()
    with factory() as session:
        lease = runs.claim(session, ident, uuid4())
    if lease is None:
        return
    done = Event()
    heartbeat = Thread(target=_heartbeat, args=(done, lease), name="automation-heartbeat", daemon=True)
    heartbeat.start()
    marker = actor_id.set(lease.owner_id)
    try:
        with factory() as session:
            spec = lease.spec
            result, state, notify = evaluate_rule(session, workspace_id=lease.workspace_id, run_id=lease.id,
                                                 kind=spec["kind"], rule=spec["rule"], instructions=spec["instructions"],
                                                 scheduled_at=lease.scheduled_at, timezone=spec["timezone"], state=lease.state)
        with factory() as session:
            runs.finish(session, lease, result, state, notify)
    except DomainError as error:
        sources = (error.details or {}).get("sources")
        result = {"title": "来源数据无法用于本次任务", "body": error.message, "sources": sources} if sources else None
        with factory() as session:
            runs.finish(session, lease, result, {}, False, error=error.message)
    except SQLAlchemyError:
        # The transaction outcome may be unknown; allow a fresh reader to recover by lease.
        log.exception("Automation database error for %s", ident)
    except Exception:
        log.exception("Automation failed for %s", ident)
        with factory() as session:
            runs.finish(session, lease, None, {}, False, error="定时任务执行失败")
    finally:
        actor_id.reset(marker)
        done.set()
        heartbeat.join()


def _run_entries(client, entries, stopping):
    for message, fields in entries:
        if stopping.is_set():
            return
        raw = fields.get("job_id") or fields.get(b"job_id")
        if isinstance(raw, bytes):
            raw = raw.decode()
        try:
            ident = UUID(str(raw))
        except ValueError:
            log.warning("Ignoring malformed automation dispatch")
        else:
            execute(ident)
        client.xack(runs.STREAM, GROUP, message)


def serve(stopping):
    consumer = f"{socket.gethostname()}-{uuid4().hex}"
    scan_at = 0.0
    while not stopping.is_set():
        try:
            with redis_client() as client:
                try:
                    client.xgroup_create(runs.STREAM, GROUP, id="0", mkstream=True)
                except ResponseError as exc:
                    if not str(exc).startswith("BUSYGROUP"):
                        raise
                while not stopping.is_set():
                    if time.monotonic() >= scan_at:
                        reclaimed = client.xautoclaim(runs.STREAM, GROUP, consumer, 65_000, "0-0", count=16)
                        _run_entries(client, reclaimed[1], stopping)
                        with session_factory()() as session:
                            ids = runs.recoverable(session)
                        for ident in ids:
                            if stopping.is_set():
                                return
                            execute(ident)
                        scan_at = time.monotonic() + 5
                    groups = client.xreadgroup(GROUP, consumer, {runs.STREAM: ">"}, count=1, block=1000)
                    for _, entries in groups or []:
                        _run_entries(client, entries, stopping)
        except (RedisError, SQLAlchemyError):
            log.warning("Automation worker storage unavailable", exc_info=True)
            stopping.wait(2)

