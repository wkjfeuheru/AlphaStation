import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import TurnEvent
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now


REPLAY_BATCH_SIZE = 200


def append_event(session: Session, *, workspace_id, thread_id, turn_id, event_type, fields):
    current = session.scalar(select(func.max(TurnEvent.thread_seq)).where(TurnEvent.thread_id == thread_id))
    seq = int(current or 0) + 1
    payload = {k: v for k, v in fields.items() if k != '_log'}
    payload["seq"] = seq
    payload["ts"] = iso(now())
    if turn_id is not None:
        payload.setdefault("turn_id", encode_id("tu", turn_id))
    identity = new_uuid()
    payload["event_id"] = str(identity)
    session.add(TurnEvent(
        id=identity, workspace_id=workspace_id, thread_id=thread_id, turn_id=turn_id,
        thread_seq=seq, type=event_type, payload=payload, created_at=now(),
    ))
    from finance_multiagent.infrastructure.persistence.session_logs import capture
    capture(session, workspace=workspace_id, stream=thread_id, event_id=identity,
            kind=event_type, fields=fields, turn_id=turn_id)
    return payload


def lock_thread(session: Session, thread_id) -> Thread:
    row = session.get(Thread, thread_id, with_for_update=True)
    if row is None:
        from finance_multiagent.shared.errors import DomainError
        raise DomainError("not_found", "线程不存在")
    return row


def publish_thread(thread_id, event_type, payload, *, persistent):
    from finance_multiagent.infrastructure.cache.redis import redis_client
    body = {"event": event_type, "persistent": persistent, "seq": payload.get("seq"), **payload}
    try:
        with redis_client() as client:
            client.publish(f"thread:{thread_id}", json.dumps(body, default=str))
    except Exception:
        return


def events_after(session: Session, thread_id, cursor, limit=REPLAY_BATCH_SIZE):
    stmt = (select(TurnEvent)
            .where(TurnEvent.thread_id == thread_id, TurnEvent.thread_seq > cursor)
            .order_by(TurnEvent.thread_seq)
            .limit(limit))
    return [{**row.payload,"seq":row.thread_seq,"event_id":str(row.id),"event":row.type,"persistent":True}
            for row in session.scalars(stmt)]
