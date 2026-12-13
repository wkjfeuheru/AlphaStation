"""Memory commands preserve the caller's Session, logical locks, and commit boundaries."""

from datetime import timedelta
from sqlalchemy import select, update
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
from finance_multiagent.infrastructure.persistence.models.knowledge import StructuredMemory
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryTombstone
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.serialization import digest
from finance_multiagent.harness.capabilities.memory.policy import _identity
from .memory_publication import _lock


def preferences(session, workspace, key=None):
    query = select(StructuredMemory).where(
        StructuredMemory.workspace_id == workspace,
        StructuredMemory.workspace_id.is_not(None),
        StructuredMemory.current.is_(True),
    )
    if key is not None:
        query = query.where(StructuredMemory.key == key)
    return list(session.scalars(query.order_by(StructuredMemory.created_at.desc())))


def lock_preference(session, workspace, key):
    _lock(session, _identity("preference-key", workspace, key))


def write_preference(session, workspace, actor, key, value, source_event, *, expected, candidate_id=None):
    lock_preference(session, workspace, key)
    duplicate = session.scalar(
        select(StructuredMemory).where(StructuredMemory.source_event_id == source_event)
    )
    if duplicate:
        require(
            duplicate.workspace_id == workspace and duplicate.user_id == actor and duplicate.key == key,
            "idempotency_conflict",
            "记忆事件已用于其他范围",
        )
        require(not session.get(MemoryTombstone, duplicate.logical_id), "memory_deleted", "记忆已删除")
        require(
            duplicate.content == value and expected == duplicate.revision - 1,
            "idempotency_conflict",
            "记忆事件已用于不同的内容",
        )
        return duplicate
    current = session.scalar(
        select(StructuredMemory)
        .where(
            StructuredMemory.workspace_id == workspace,
            StructuredMemory.key == key,
            StructuredMemory.current.is_(True),
        )
        .with_for_update()
    )
    version = current.revision if current else 0
    require(expected == version, "stale_version", "偏好版本已变更", {"revision": version})
    logical = current.logical_id if current else _identity("preference", workspace, key, source_event)
    require(not session.get(MemoryTombstone, logical), "memory_deleted", "记忆已删除")
    if current:
        current.current = False
        session.flush()
    row = StructuredMemory(
        id=new_uuid(),
        user_id=actor,
        workspace_id=workspace,
        key=key,
        logical_id=logical,
        revision=version + 1,
        content=value,
        source_event_id=source_event,
        current=True,
        created_at=now(),
        candidate_id=candidate_id,
    )
    session.add(row)
    session.flush()
    return row


def _current_heads(session, workspace, identities):
    keys = {key for key in identities if key is not None}
    if not keys:
        return {}
    return {
        head.logical_id: head
        for head in session.scalars(
            select(MemoryHead)
            .where(MemoryHead.workspace_id == workspace, MemoryHead.logical_id.in_(keys))
            .execution_options(populate_existing=True)
        )
    }


def delete_memory(session, actor, logical, *, expected, authorized):
    """Immediate logical deletion; an outbox consumer erases vector payloads."""
    _lock(session, logical)
    tombstone = session.get(MemoryTombstone, logical)
    if tombstone:
        require(
            tombstone.user_id == actor
            or (tombstone.workspace_id and authorized(session, actor, tombstone.workspace_id)),
            "not_found",
            "记忆不存在",
        )
        require(expected == tombstone.revision, "stale_version", "记忆版本已变化")
        return
    preference = session.scalar(
        select(StructuredMemory)
        .where(
            StructuredMemory.logical_id == logical,
            StructuredMemory.current.is_(True),
            StructuredMemory.workspace_id.is_not(None),
        )
        .with_for_update()
    )
    head = session.get(MemoryHead, logical, with_for_update=True)
    require(
        (preference and authorized(session, actor, preference.workspace_id))
        or (head and authorized(session, actor, head.workspace_id)),
        "not_found",
        "记忆不存在",
    )
    revision = preference.revision if preference else head.revision
    require(expected == revision, "stale_version", "记忆版本已变化")
    session.add(
        MemoryTombstone(
            logical_id=logical,
            user_id=actor,
            workspace_id=head.workspace_id if head else preference.workspace_id,
            revision=revision,
            deleted_at=now(),
        )
    )
    session.execute(
        update(StructuredMemory)
        .where(StructuredMemory.logical_id == logical, StructuredMemory.workspace_id.is_not(None))
        .values(current=False, content={})
    )
    session.execute(
        update(MemoryJob)
        .where(MemoryJob.logical_id == logical, MemoryJob.status.in_(["pending", "running"]))
        .values(status="failed", error="memory_deleted", payload={}, lease_until=None)
    )
    if head:
        head.deleted_at = now()
        from finance_multiagent.infrastructure.events.outbox import enqueue

        enqueue(
            session,
            "memory.deleted",
            {
                "workspace_id": str(head.workspace_id),
                "logical_id": str(logical),
                "collection": head.collection,
            },
        )
    session.flush()


def enqueue(
    session,
    *,
    workspace,
    actor,
    source_event,
    kind,
    content,
    source,
    logical=None,
    expected=0,
    validity=None,
    authorized,
    enabled,
    make_payload,
):
    require(authorized(session, actor, workspace), "permission_denied", "工作区不可写入记忆")
    require(enabled(workspace), "embedding_unavailable", "此工作区未开通 DashScope 语义记忆")
    logical = logical or _identity("experience", workspace, source_event)
    payload = make_payload(kind, content, source)
    if validity is not None:
        require(validity and validity > now(), "invalid_argument", "记忆有效期必须晚于当前时间")
    payload["valid_until"] = validity.isoformat() if validity else None
    _lock(session, logical)
    require(not session.get(MemoryTombstone, logical), "memory_deleted", "该记忆已删除，旧事件不能恢复")
    signature = digest(payload)
    prior = session.scalar(select(MemoryJob).where(MemoryJob.source_event_id == source_event))
    if prior:
        require(
            prior.logical_id == logical
            and prior.workspace_id == workspace
            and prior.actor_id == actor
            and prior.payload_hash == signature
            and prior.expected_revision == expected,
            "idempotency_conflict",
            "记忆写入事件已用于其他内容",
        )
        return prior
    head = session.get(MemoryHead, logical)
    require(not head or head.workspace_id == workspace, "not_found", "工作区记忆不存在")
    require((head.revision if head else 0) == expected, "stale_version", "工作区记忆版本已变化")
    # Serialize corrections before the provider call, including across workers.
    busy = session.scalar(
        select(MemoryJob.id)
        .where(MemoryJob.logical_id == logical, MemoryJob.status.in_(["pending", "running"]))
        .limit(1)
    )
    require(not busy, "state_conflict", "此记忆已有待发布版本")
    row = MemoryJob(
        id=new_uuid(),
        source_event_id=source_event,
        workspace_id=workspace,
        actor_id=actor,
        logical_id=logical,
        expected_revision=expected,
        payload=payload,
        payload_hash=signature,
        status="pending",
        attempts=0,
        available_at=now(),
        created_at=now(),
    )
    session.add(row)
    session.flush()
    return row


def claim_job(session, permit_work):
    from sqlalchemy import or_

    if not permit_work(session):
        return None
    entry = session.scalar(
        select(MemoryJob)
        .where(
            MemoryJob.available_at <= now(),
            or_(
                MemoryJob.status == "pending",
                (MemoryJob.status == "running") & (MemoryJob.lease_until < now()),
            ),
        )
        .order_by(MemoryJob.available_at, MemoryJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if not entry:
        return None
    if entry.attempts >= 6:
        entry.status, entry.error = "failed", "retry_exhausted"
        session.commit()
        return None
    entry.status, entry.lease_until = "running", now() + timedelta(seconds=90)
    entry.attempts += 1
    session.commit()
    return entry
