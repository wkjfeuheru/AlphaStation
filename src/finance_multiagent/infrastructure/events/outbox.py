"""Transactional outbox: enqueue in the business TX, deliver at-least-once after commit."""

import json
from datetime import timedelta
from uuid import UUID

from sqlalchemy import DateTime, Integer, Text, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
_handler = None
_permit = None


def configure(handler, permit):
    global _handler, _permit
    _handler, _permit = handler, permit


def permit_work(session):
    if _permit is None:
        raise RuntimeError("Outbox consumers have not been configured")
    return _permit(session)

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
    # Releasing a savepoint does not make its outbox rows visible to other sessions.
    if session.in_nested_transaction():
        return
    ids = list(session.info.pop("outbox_ids", []) or [])
    if not ids:
        return
    try:
        from finance_multiagent.infrastructure.persistence.session import session_factory

        with session_factory()() as follow:
            deliver_ids(follow, ids)
    except Exception:
        return


@event.listens_for(Session, "after_soft_rollback")
def _discard_rolled_back_ids(session, transaction):
    if transaction.parent is None:
        session.info.pop("outbox_ids", None)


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
    pending_ids = list(session.info.get("outbox_ids", []))
    try:
        # Receipts and business mutations must either both commit or both roll back.
        # A failed SQL statement must not poison the transaction saving retry state.
        with session.begin_nested():
            _handle(session, row)
            row.status = "sent"
            row.sent_at = now()
        return True
    except Exception:
        session.info["outbox_ids"] = pending_ids
        row.attempts += 1
        delay = BACKOFF[min(row.attempts, len(BACKOFF)) - 1]
        row.available_at = now() + timedelta(seconds=delay)
        if row.attempts >= 8:
            row.status = "failed"
        return False


def _handle(session, row):
    if _handler is None:
        raise RuntimeError("Outbox consumers have not been configured")
    return _handler(session, row)








