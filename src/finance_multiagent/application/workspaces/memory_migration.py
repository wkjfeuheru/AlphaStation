"""Resumable reindex of authorized legacy vector heads through the regular publisher."""

from datetime import datetime

from sqlalchemy import select

from finance_multiagent.application.research import memory
from finance_multiagent.harness.capabilities.memory.policy import _identity
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead, MemoryJob
from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate
from finance_multiagent.shared.errors import require


def migrate_one(session, workspace, actor, logical, *, apply=False, reextract=False):
    require(
        memory._workspace(session, actor, workspace) and memory.allowed_workspace(workspace),
        "permission_denied",
        "工作区或向量授权不可用",
    )
    head = session.get(MemoryHead, logical, populate_existing=True)
    require(head and head.workspace_id == workspace, "not_found", "工作区经验不存在")
    if head.schema_version >= 2 or head.deleted_at:
        return "skipped"
    original = memory.vector_detail(session, head)
    require(original, "memory_unavailable", "经验已失效、受限或向量正文不可用")
    source = dict(original.get("source") or {})
    source.update(
        migrated_from_revision=head.revision, previous_source_event_id=original.get("source_event_id")
    )
    candidate = session.get(MemoryCandidate, head.candidate_id) if head.candidate_id else None
    content = memory.prompts.body(original)
    if candidate and content["text"] == candidate.content["text"]:
        content = memory.prompts.body(candidate.content)
        source.update(
            candidate_id=str(candidate.id),
            events=candidate.content["source_event_ids"],
            stream_id=str(candidate.stream_id),
            evidence_status=candidate.content["evidence_status"],
        )
        if candidate.origin == "intent":
            source["confidence"] = candidate.confidence
    elif not content["conditions"]:
        content["conditions"] = source.get("conditions", "")
    source.setdefault("evidence_status", "unverified")
    source["missing_fields"] = [key for key, value in content.items() if not value]
    event = _identity("memory-v2", workspace, logical, head.revision)
    previous = session.scalar(select(MemoryJob).where(MemoryJob.source_event_id == event))
    if previous:
        return previous.status
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob

    pending = session.get(MemoryGenerationJob, _identity("memory-reextract", event))
    if pending:
        return "review_" + pending.status
    if not apply:
        return "ready"
    if reextract and source["missing_fields"]:
        return schedule_reextraction(session, head, actor, event)
    validity = original.get("valid_until")
    job = memory.enqueue(
        session,
        workspace=workspace,
        actor=actor,
        source_event=event,
        kind="experience",
        content=content,
        source=source,
        logical=logical,
        expected=head.revision,
        validity=datetime.fromisoformat(validity) if validity else None,
    )
    return job.status


def schedule_reextraction(session, head, actor, event):
    """Archive only an authorized version reference. Never copy old text into a permanent transcript."""
    from finance_multiagent.infrastructure.persistence import session_logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.shared.clock import now
    from . import memory_generation as service

    require(
        service.enabled() and session_logs.enabled(), "configuration_error", "重新提炼需启用日志和记忆生成"
    )
    service.lock_workspace(session, head.workspace_id)
    ident = _identity("memory-reextract", event)
    existing = session.get(MemoryGenerationJob, ident)
    if existing:
        return existing.status
    target = {"logical_id": str(head.logical_id), "revision": head.revision}
    session_logs.append(
        session,
        workspace=head.workspace_id,
        stream=ident,
        event_id=event,
        actor=actor,
        kind="legacy.reextract",
        payload=target,
    )
    session.add(
        MemoryGenerationJob(
            id=ident,
            workspace_id=head.workspace_id,
            actor_id=actor,
            stream_id=ident,
            source_id=event,
            kind="distillation",
            status="pending",
            progress={"migration": target, "thresholds": service.thresholds()},
            available_at=now(),
            created_at=now(),
        )
    )
    session.flush()
    return "pending_review_job"


def migration_input(session, job):
    from uuid import UUID

    target = job.progress["migration"]
    head = session.get(MemoryHead, UUID(target["logical_id"]), populate_existing=True)
    require(
        head
        and head.workspace_id == job.workspace_id
        and head.revision == target["revision"]
        and memory.allowed_workspace(head.workspace_id),
        "stale_version",
        "旧经验已变更或没有授权",
    )
    item = memory.vector_detail(session, head)
    require(item, "memory_unavailable", "旧经验已失效或无法访问")
    return memory.prompts.body(item)
