"""Transactional outbox: enqueue in the business TX, deliver at-least-once after commit."""

import json
from datetime import timedelta
from uuid import UUID

from sqlalchemy import DateTime, Integer, Text, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from finance_multiagent.db.models import Base
from ..core.ids import decode_id, new_uuid
from ..core.clock import now
from finance_multiagent.services.release_control import permit_work

BACKOFF = (1, 5, 15, 60, 300)


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    topic: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[object] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))


@event.listens_for(Session, "after_commit")
def _deliver_after_commit(session):
    ids = list(session.info.pop("outbox_ids", []) or [])
    if not ids:
        return
    try:
        from finance_multiagent.db.session import session_factory

        with session_factory()() as follow:
            deliver_ids(follow, ids)
    except Exception:
        return


def _json_payload(payload):
    return json.loads(json.dumps(payload or {}, default=str))


def enqueue(session, topic, payload, *, identity=None):
    stamp = now()
    row = Outbox(
        id=identity or new_uuid(),
        topic=topic,
        payload=_json_payload(payload),
        status="pending",
        attempts=0,
        available_at=stamp,
        created_at=stamp,
    )
    session.add(row)
    session.flush()
    session.info.setdefault("outbox_ids", []).append(row.id)
    return row.id


def drain(session, limit=32):
    if not permit_work(session):
        return 0
    rows = list(
        session.scalars(
            select(Outbox)
            .where(Outbox.status == "pending", Outbox.available_at <= now())
            .order_by(Outbox.available_at, Outbox.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    delivered = 0
    for row in rows:
        if deliver(session, row):
            delivered += 1
    if rows:
        session.commit()
    return delivered


def deliver_ids(session, ids):
    if not permit_work(session):
        return
    for ident in ids:
        row = session.get(Outbox, ident, with_for_update=True)
        if row is None or row.status != "pending":
            continue
        deliver(session, row)
    session.commit()


def deliver(session, row):
    try:
        _handle(session, row)
        row.status = "sent"
        row.sent_at = now()
        return True
    except Exception:
        row.attempts += 1
        delay = BACKOFF[min(row.attempts, len(BACKOFF)) - 1]
        row.available_at = now() + timedelta(seconds=delay)
        if row.attempts >= 8:
            row.status = "failed"
        return False


def _handle(session, row):
    topic, payload = row.topic, row.payload or {}
    if topic == 'root.event':
        from finance_multiagent.db.orchestration import PlanEvent
        from finance_multiagent.db.models import TurnEvent
        from finance_multiagent.services.root_execution import consume
        item = session.get(PlanEvent, UUID(payload['event_id']))
        if item is None:
            raise ValueError('missing durable root event')
        if item.thread_id and item.thread_seq:
            from sqlalchemy import select
            mirror = session.scalar(select(TurnEvent).where(TurnEvent.thread_id == item.thread_id,
                                                            TurnEvent.thread_seq == item.thread_seq))
            if mirror:
                from ..core.infra import redis_client
                with redis_client() as client:
                    client.publish(f'thread:{item.thread_id}', json.dumps(
                        {'event': item.type, 'persistent': True, 'seq': mirror.thread_seq, **mirror.payload}, default=str))
        if consume(session, 'root.scheduler', item.id):
            if item.type.startswith(('task.', 'supplement.')):
                from finance_multiagent.services import planning_runtime, root_execution
                planning_runtime.advance(session, root_execution.locked(session, item.plan_id), event=item)
            elif item.type == "plan.succeeded":
                from finance_multiagent.services.research_memory import completed
                completed(session,item)
        if item.type in {"delivery.completed", "delivery.action_required", "export.completed", "export.failed", "plan.failed"}:
            from finance_multiagent.services.notifications import publish_research_event
            if consume(session, "root.notification", item.id):
                publish_research_event(session, item)
        return
    if topic == "automation.dispatch":
        from ..core.infra import redis_client
        from finance_multiagent.services.automation_runs import STREAM
        with redis_client() as client:
            client.xadd(STREAM, {"job_id": payload["job_id"]}, maxlen=10000)
    elif topic == "notification.create":
        _notify(session, row.id, payload)
    elif topic == "audit.write":
        _audit(session, payload)
    elif topic in {"approval.resume", "approval.decided"}:
        _resume(session, payload)
    else:
        return


def _notify(session, outbox_id, payload):
    from finance_multiagent.services.notifications import publish
    publish(session, outbox_id, payload)


def _audit(session, payload):
    from finance_multiagent.db.models import AuditLog
    from ..core.ids import decode_id as parse

    target = payload.get("target_id")
    session.add(
        AuditLog(
            id=_uuid(payload.get("id")) or new_uuid(),
            workspace_id=_uuid(payload.get("workspace_id")) if payload.get("workspace_id") else None,
            actor_id=payload["actor_id"],
            actor_role=payload.get("actor_role"),
            action=payload["action"],
            target_type=payload.get("target_type"),
            target_id=None if not target else (target if not isinstance(target, str) else _uuid(target)),
            detail=payload.get("detail"),
            ip=payload.get("ip"),
            request_id=payload.get("request_id"),
            created_at=now(),
        )
    )


def _uuid(value):
    from uuid import UUID

    try:
        return UUID(str(value))
    except ValueError:
        try:
            return decode_id(str(value).split("_")[0], value)
        except Exception:
            return None


def _resume(session, payload):
    from finance_multiagent.db.models import Plan

    public = payload.get("plan_id")
    if not public:
        return
    plan = session.get(Plan, decode_id("pl", public), with_for_update=True)
    if plan is None or plan.status != "running":
        return
