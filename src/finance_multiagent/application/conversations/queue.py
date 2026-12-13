"""Postgres is authoritative for FIFO order and worker attempt ownership."""
from datetime import timedelta

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import aliased

from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.clock import now
from finance_multiagent.application.conversations.service import concurrency_limit
from finance_multiagent.application.conversations.service import public_steer

LEASE = timedelta(seconds=90)


class LeaseLost(TurnCancelled):
    """Stop this attempt without cancelling the successor or its plans."""


def owns(turn, token):
    return (token is not None and turn is not None and turn.status == "running" and turn.lease_token == token
            and turn.heartbeat_at is not None and turn.heartbeat_at > now() - LEASE)


def head_of_queue():
    prior = aliased(Turn)
    return ~exists(select(prior.id).where(prior.thread_id == Turn.thread_id,
                   or_(prior.status == "running", and_(prior.status == "queued", prior.seq < Turn.seq))))


def has_capacity(db, turn_id):
    db.execute(text("SELECT pg_advisory_xact_lock(782512003)"))
    if db.scalar(select(func.count()).select_from(Turn).where(Turn.status == "running")) >= concurrency_limit():
        return False
    return db.scalar(select(Turn.id).where(Turn.id == turn_id, head_of_queue())) is not None


def check_lease(session, turn_id, token):
    state = session.execute(select(Turn.status, Turn.lease_token, Turn.heartbeat_at).where(Turn.id == turn_id)).first()
    if state is not None and state.status == "cancelled":
        return True
    if not owns(state, token):
        raise LeaseLost()
    return False


def guard_write(db, turn, token):
    lock_thread(db, turn.thread_id)
    if check_lease(db, turn.id, token):
        raise TurnCancelled()


def take_steers(db, turn, token):
    lock_thread(db, turn.thread_id)
    row = db.get(Turn, turn.id, with_for_update=True, populate_existing=True)
    if not owns(row, token):
        raise LeaseLost()
    updated, messages, events = [], [], []
    for item in row.steers:
        if item.get("attempt") != str(token):
            item = {**item, "status": "applied", "attempt": str(token)}
            messages.append({"role":"user", "content":item["content"], "id":item["steer_id"]})
            events.append(append_event(db, workspace_id=row.workspace_id, thread_id=row.thread_id,
                                       turn_id=row.id, event_type="turn.steer_applied", fields=public_steer(item)))
        updated.append(item)
    if messages:
        row.steers = updated
    db.commit()
    for event in events:
        publish_thread(turn.thread_id, "turn.steer_applied", event, persistent=True)
    return messages

