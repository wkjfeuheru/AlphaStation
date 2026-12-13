from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import defer

from finance_multiagent.infrastructure.persistence.models.models import ApiIdempotency
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now


def find_receipt(session, actor_id, path, key, request_hash, *, durable=False):
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{actor_id}/{path}/{key}"},
    )
    query = select(ApiIdempotency).where(
        ApiIdempotency.actor_id == actor_id, ApiIdempotency.path == path, ApiIdempotency.key == key,
    )
    # Durable receipts do not depend on expiry. Older max-UTC sentinels can
    # exceed Python's datetime range when PostgreSQL renders them in UTC+offset.
    row = session.scalar(query.options(defer(ApiIdempotency.expires_at)) if durable else query)
    if row is not None and not durable and row.expires_at <= now():
        session.delete(row)
        session.flush()
        return None
    if row is not None and row.request_hash != request_hash:
        raise DomainError("idempotency_conflict", "同一幂等键对应了不同的请求内容")
    return row


def save_receipt(session, actor_id, path, key, request_hash, status, body, *, durable=False):
    session.add(ApiIdempotency(
        id=new_uuid(), actor_id=actor_id, path=path, key=key, request_hash=request_hash,
        response_status=status, response_json=body,
        expires_at=datetime(9998, 12, 31, tzinfo=timezone.utc) if durable else now() + timedelta(hours=24),
    ))
