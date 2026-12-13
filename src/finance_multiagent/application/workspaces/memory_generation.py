"""Consent and publication orchestration shared by live intent and completed runs."""

from datetime import timedelta
import hashlib
import json
import os
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from sqlalchemy import select, text, or_
from sqlalchemy.dialects.postgresql import insert

from finance_multiagent.harness.capabilities.memory import schemas, keys, prompts
from finance_multiagent.harness.capabilities.memory.distillation import content_key
from finance_multiagent.harness.runtime.session_logs import sanitize
from finance_multiagent.infrastructure.persistence.models.memory_generation import (
    SessionLogEntry,
    MemoryCandidate,
    MemoryGenerationJob,
)
from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
from finance_multiagent.infrastructure.persistence.models.knowledge import (
    MemoryTombstone,
    MemoryJob,
    MemoryHead,
)
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.application.research import memory
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError, require


def enabled():
    return os.getenv("FMA_MEMORY_GENERATION", "0") == "1"


def authorize(session, workspace, actor):
    require(memory._workspace(session, actor, workspace), "permission_denied", "当前无权访问这条记忆")


def fingerprint(value):
    return hashlib.sha256(content_key(value).encode()).hexdigest()


def thresholds():
    fallback = os.getenv("FMA_MEMORY_INTENT_THRESHOLD", ".90")
    values = {
        kind: float(os.getenv(f"FMA_MEMORY_{kind.upper()}_THRESHOLD", fallback))
        for kind in ("preference", "experience")
    }
    require(all(0 <= v <= 1 for v in values.values()), "configuration_error", "记忆置信度阈值超出范围")
    return values


def current_preference(session, workspace, actor, key):
    rows = memory.preferences(session, workspace, actor, key)
    return rows[0] if rows else None


def lock_workspace(session, workspace):
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 71304))"), {"key": str(workspace)}
    )


def content_id(value):
    return fingerprint(
        json.dumps([value["kind"], value.get("key"), prompts.body(value)], ensure_ascii=False, sort_keys=True)
    )


def snapshot(session, workspace):
    from sqlalchemy import func

    count, stamp = session.execute(
        select(func.count(), func.max(MemoryHead.updated_at)).where(
            MemoryHead.workspace_id == workspace, MemoryHead.deleted_at.is_(None)
        )
    ).one()
    return f"{count}/{stamp}" if count else ""


def emit(session, row, kind, **payload):
    from finance_multiagent.infrastructure.persistence.session_logs import append

    append(
        session,
        workspace=row.workspace_id,
        stream=row.stream_id,
        event_id=uuid4(),
        actor=row.actor_id,
        kind="memory." + kind,
        payload={"candidate_id": str(row.id), "status": row.status, **payload},
    )


def propose(
    session,
    *,
    workspace,
    actor,
    source,
    stream,
    value,
    status,
    confidence,
    origin,
    requires_edit=False,
    explicit=False,
    reason=None,
    comparison=None,
):
    authorize(session, workspace, actor)
    value = sanitize(
        schemas.parse({"kind": "experience", **value, "confidence": confidence}).model_dump(mode="json")
    )
    kind = value["kind"]
    value.update(requires_edit=requires_edit, explicit=explicit)
    key = content_id(value)
    lock_workspace(session, workspace)
    previous = session.scalar(
        select(MemoryCandidate).where(
            MemoryCandidate.workspace_id == workspace,
            MemoryCandidate.source_id == source,
            MemoryCandidate.fingerprint == key,
        )
    )
    if previous:
        return previous
    ident = uuid5(NAMESPACE_URL, f"fma-memory/{workspace}/{source}/{key}")
    target = uuid5(NAMESPACE_URL, f"fma-experience/{ident}") if kind == "experience" else None
    expected, operation = 0, "create"
    # A later extraction of the same source cannot bypass a pending or rejected intent.
    if origin == "distillation":
        decisions = session.scalars(
            select(MemoryCandidate).where(
                MemoryCandidate.workspace_id == workspace,
                MemoryCandidate.actor_id == actor,
                MemoryCandidate.stream_id == stream,
                MemoryCandidate.status.in_(["pending", "rejected", "expired", "deleted"]),
            )
        )
        sources = list(
            session.scalars(
                select(SessionLogEntry).where(
                    SessionLogEntry.id.in_([UUID(x) for x in value["source_event_ids"]])
                )
            )
        )

        def blocked(prior):
            if prior.kind != kind and not (prior.status == "rejected" and prior.origin == "intent"):
                return False
            if kind == "preference" and prior.kind == kind and prior.content.get("key") != value["key"]:
                return False
            if set(prior.content["source_event_ids"]) & set(value["source_event_ids"]):
                return True
            if prior.origin != "intent":
                return False
            origin_event = session.get(SessionLogEntry, prior.source_id)
            if not origin_event:
                return False
            origin_body = origin_event.body
            return any(
                (origin_body.get("plan_id") and e.body.get("plan_id") == origin_body["plan_id"])
                or (origin_body.get("turn_id") and e.body.get("turn_id") == origin_body["turn_id"])
                for e in sources
            )

        if any(blocked(r) for r in decisions):
            status = "suppressed"
    if status in {"pending", "accepted"}:
        prior = session.scalar(
            select(MemoryCandidate)
            .where(
                MemoryCandidate.workspace_id == workspace,
                MemoryCandidate.kind == kind,
                MemoryCandidate.fingerprint == key,
                MemoryCandidate.status.in_(
                    ["accepted", "publishing", "pending", "deleted", "rejected", "expired"]
                ),
            )
            .order_by(MemoryCandidate.created_at.desc())
            .limit(1)
        )
        if prior and (prior.status in {"accepted", "publishing", "pending"} or not explicit):
            status, operation, reason = "suppressed", "duplicate", "相同内容已有写入或确认记录"
    if status in {"pending", "accepted"} and kind == "preference":
        current = current_preference(session, workspace, actor, value["key"])
        if current:
            expected, target, operation = current.revision, current.logical_id, "update"
            if keys.preference_identity(current.key, current.content["text"]) == keys.preference_identity(
                current.key, value["text"]
            ) and content_key(current.content.get("conditions", "")) == content_key(value["conditions"]):
                status, operation = "suppressed", "duplicate"
            elif not (origin == "intent" and explicit and value.get("update_requested")):
                status, reason = "pending", "与已有偏好冲突"
        elif value["key"] not in keys.STANDARD:
            status, reason = "pending", "确认新增自定义偏好键"
    if status in {"accepted", "pending"} and kind == "experience":
        comparison = comparison or {}
        relation = comparison.get("relation")
        value["snapshot"] = comparison.get("snapshot", "")
        newer = value["snapshot"] != snapshot(session, workspace)
        if relation == "unavailable" or newer:
            status, reason = "pending", "无法完成经验冲突核验，请人工检查"
        elif relation in {"duplicate", "merge", "conflict", "migration"}:
            target, expected = UUID(comparison["target"]), comparison["revision"]
            head = session.get(MemoryHead, target, populate_existing=True)
            require(
                head
                and head.workspace_id == workspace
                and not head.deleted_at
                and head.revision == expected
                and memory._generated_available(session, head.candidate_id, actor),
                "stale_version",
                "待比较经验已发生变化",
            )
            if head.candidate_id:
                value["previous_candidate_id"] = str(head.candidate_id)
            operation = relation
            if relation == "duplicate":
                status, reason = "suppressed", "与当前经验重复"
            else:
                status, reason = "pending", comparison["reason"]
        if status != "suppressed" and not all(value.get(k) for k in ("situation", "action", "outcome")):
            status, reason = "pending", "请核对适用情境、行动和效果"
    row = MemoryCandidate(
        id=ident,
        workspace_id=workspace,
        actor_id=actor,
        stream_id=stream,
        source_id=source,
        target_id=target,
        kind=kind,
        operation=operation,
        expected_revision=expected,
        fingerprint=key,
        origin=origin,
        content=value,
        status=status,
        confidence=confidence,
        reason=reason,
        version=1,
        expires_at=now() + timedelta(days=int(os.getenv("FMA_MEMORY_CONFIRMATION_TTL_DAYS", "7"))),
        created_at=now(),
    )
    session.add(row)
    session.flush()
    if status == "pending":
        request_review(session, row)
    emit(session, row, "proposed", origin=origin, confidence=confidence)
    return row


def request_review(session, row):
    # plan_id is intentionally null: memory consent survives the research terminal transition.
    session.merge(
        PendingAction(
            id=row.id,
            plan_id=None,
            delivery_id=None,
            user_id=row.actor_id,
            kind="memory_confirmation",
            status="pending",
            version=row.version,
            detail={
                "candidate_id": str(row.id),
                "workspace_id": str(row.workspace_id),
                "content": row.content["text"],
                "evidence_status": row.content["evidence_status"],
                "scope": "workspace",
            },
            created_at=now(),
        )
    )
    from finance_multiagent.application.operations.notifications import notify
    from finance_multiagent.shared.ids import encode_id

    notify(
        session,
        row.actor_id,
        "info",
        "有一条研究记忆等待确认",
        None,
        "#/workspace/" + encode_id("ws", row.workspace_id),
    )


def refresh_target(session, row):
    """Never apply a decision against an unseen target version."""
    lock_workspace(session, row.workspace_id)
    if row.kind == "preference":
        from finance_multiagent.infrastructure.persistence.memory_commands import lock_preference

        lock_preference(session, row.workspace_id, row.content["key"])
        current = current_preference(session, row.workspace_id, row.actor_id, row.content["key"])
        if not current and memory.commands.preferences(session, row.workspace_id, row.content["key"]):
            row.status = "restricted"
            emit(session, row, "failed", error="source_authorization_required")
            return False
        revision, target = (current.revision, current.logical_id) if current else (0, None)
    else:
        head = session.get(MemoryHead, row.target_id, populate_existing=True)
        if head and (
            head.deleted_at
            or head.workspace_id != row.workspace_id
            or not memory._generated_available(session, head.candidate_id, row.actor_id)
        ):
            row.status = "restricted"
            return False
        revision, target = (head.revision if head else 0), row.target_id
    if revision == row.expected_revision and target == row.target_id:
        return True
    row.expected_revision, row.target_id = revision, target
    reopen(session, row, "目标记忆已变更，请重新核对")
    return False


def reopen(session, row, reason):
    row.status, row.reason, row.version, row.decision = "pending", reason, row.version + 1, None
    row.expires_at = now() + timedelta(days=int(os.getenv("FMA_MEMORY_CONFIRMATION_TTL_DAYS", "7")))
    request_review(session, row)
    emit(session, row, "reopened", reason=reason)


def decide(session, ident, actor, *, version, decision, content=None, fields=None):
    require(decision in {"accept", "reject"}, "invalid_argument", "无效记忆决定")
    row = session.get(MemoryCandidate, ident, with_for_update=True, populate_existing=True)
    require(row and row.actor_id == actor, "not_found", "待确认记忆不存在")
    authorize(session, row.workspace_id, actor)
    content = sanitize(content)
    fields = sanitize(fields)
    proposed = {"version": version, "decision": decision, "content": content}
    if fields is not None:
        proposed["fields"] = fields
    if row.decision:
        require(row.decision == proposed, "idempotency_conflict", "此版本已有不同的决定")
        return row
    require(row.status == "pending" and row.version == version, "stale_version", "候选已改变")
    require(row.expires_at > now(), "approval_expired", "确认已过期，未写入记忆")
    if decision == "accept":
        require(
            not row.content.get("requires_edit") or bool(content and content.strip()),
            "memory_content_required",
            "请明确填写希望保存的方法、经验或案例",
        )
        require(
            not (row.target_id and session.get(MemoryTombstone, row.target_id)),
            "memory_deleted",
            "记忆已删除",
        )
        source_access(session, row)
        if not refresh_target(session, row):
            return row
        if fields is not None:
            allowed = (
                {"conditions"}
                if row.kind == "preference"
                else {"situation", "conditions", "action", "outcome"}
            )
            require(
                set(fields) <= allowed and all(isinstance(v, str) and len(v) <= 300 for v in fields.values()),
                "invalid_argument",
                "记忆字段无效",
            )
            row.content = {**row.content, **fields, "evidence_status": "user_provided"}
        if row.operation == "merge":
            require(bool(fields and content), "memory_content_required", "请核对并填写合并后的完整经验")
    if content is not None and decision == "accept":
        require(
            isinstance(content, str) and 0 < len(content.strip()) <= 1000,
            "invalid_argument",
            "记忆正文须为 1–1000 字",
        )
        row.content = {
            **row.content,
            "text": content.strip(),
            "evidence_status": "user_provided",
            "requires_edit": False,
        }
    row.decision, row.status, row.version = (
        proposed,
        "accepted" if decision == "accept" else "rejected",
        row.version + 1,
    )
    pending = session.get(PendingAction, row.id, with_for_update=True)
    if pending:
        pending.status, pending.version = "resolved", pending.version + 1
    from finance_multiagent.application.operations.audit import record

    record(
        session,
        workspace_id=row.workspace_id,
        actor=session.get(User, actor),
        action="memory." + decision,
        target_type="memory_candidate",
        target_id=row.id,
        detail={"version": version},
        request_id=None,
    )
    emit(session, row, "confirmed" if decision == "accept" else "rejected")
    return row


def schedule(session, stream=None):
    if not enabled():
        return
    query = select(SessionLogEntry).where(
        ~SessionLogEntry.id.in_(select(MemoryGenerationJob.source_id)),
        SessionLogEntry.body["type"].astext.in_(
            [
                "turn.queued",
                "turn.steer_received",
                "supplement.received",
                "plan.created",
                "plan.succeeded",
                "plan.failed",
                "plan.cancelled",
                "turn.completed",
                "turn.failed",
                "turn.cancelled",
            ]
        ),
    )
    if stream:
        query = query.where(SessionLogEntry.stream_id == stream)
    for entry in session.scalars(query.order_by(SessionLogEntry.seq).limit(128)):
        event = entry.body
        if not event.get("actor_id"):
            continue
        kind = (
            "intent"
            if event["type"] in {"turn.queued", "turn.steer_received", "supplement.received", "plan.created"}
            else "distillation"
        )
        # Research owns its completion; the admission acknowledgement is not its final answer.
        if event.get("turn_id") and not event.get("plan_id") and kind == "distillation":
            from finance_multiagent.infrastructure.persistence.models.models import Turn

            turn = session.get(Turn, UUID(event["turn_id"]))
            if turn and (turn.answer_json or {}).get("research_plan_id"):
                kind = "distillation"  # persisted as skipped below, not reconsidered every poll
                skip = True
            else:
                skip = False
        else:
            skip = event["type"] == "plan.created" and bool(event.get("turn_id"))
        skip = skip or (
            kind == "intent" and bool(event["payload"].get("user_input", {}).get("memory_event_id"))
        )
        session.execute(
            insert(MemoryGenerationJob)
            .values(
                id=uuid4(),
                workspace_id=UUID(event["workspace_id"]),
                actor_id=UUID(event["actor_id"]),
                stream_id=entry.stream_id,
                source_id=entry.id,
                kind=kind,
                status="skipped" if skip else "pending",
                progress={"source_seq": entry.seq, "policy_version": "v2", "thresholds": thresholds()},
                attempts=0,
                calls=0,
                input_bytes=0,
                available_at=now(),
                created_at=now(),
            )
            .on_conflict_do_nothing()
        )


def source_access(session, row):
    """Validate the entire derived source set before display, inference and publication."""
    authorize(session, row.workspace_id, row.actor_id)
    if row.content.get("previous_candidate_id"):
        previous = session.get(MemoryCandidate, UUID(row.content["previous_candidate_id"]))
        require(
            previous
            and previous.workspace_id == row.workspace_id
            and previous.id != row.id
            and memory._generated_available(session, previous.id, row.actor_id),
            "source_authorization_required",
            "前序经验来源受限",
        )
    identifiers = [UUID(x) for x in row.content["source_event_ids"]]
    entries = list(session.scalars(select(SessionLogEntry).where(SessionLogEntry.id.in_(identifiers))))
    require(
        len(entries) == len(set(identifiers))
        and all(
            e.stream_id == row.stream_id and e.body["workspace_id"] == str(row.workspace_id) for e in entries
        ),
        "source_authorization_required",
        "来源日志不存在或不属于本次记忆",
    )
    from finance_multiagent.application.provenance.evidence import (
        source_receipts,
        require_receipts,
        material_refs,
    )
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.application.provenance.evidence import run_content

    plans = {UUID(e.body["plan_id"]) for e in entries if e.body.get("plan_id")}
    for entry in entries:
        refs = material_refs(entry.body["payload"])
        require_receipts(session, source_receipts(session, refs, row.workspace_id))
    for plan in plans:
        for model in (TaskRun, PlanRun):
            for run in session.scalars(select(model).where(model.plan_id == plan)):
                require(
                    run_content(session, run, {"available": True}) == {"available": True},
                    "source_authorization_required",
                    "来源执行记录已受限",
                )


def publish_ready(session):
    allowed = [
        UUID(v.strip())
        for v in os.getenv("FMA_S5_EMBED_WORKSPACES", "").split(",")
        if memory._logical_id(v.strip()) and memory.embedding.enabled()
    ]
    ready = (MemoryCandidate.status == "accepted") & (
        (MemoryCandidate.kind == "preference") | MemoryCandidate.workspace_id.in_(allowed)
    )
    done = (MemoryCandidate.status == "publishing") & MemoryCandidate.publication_id.in_(
        select(MemoryJob.id).where(MemoryJob.status.in_(["published", "failed"]))
    )
    expired = (MemoryCandidate.status == "pending") & (MemoryCandidate.expires_at <= now())
    rows = session.scalars(
        select(MemoryCandidate)
        .where(or_(ready, done, expired))
        .order_by(MemoryCandidate.workspace_id, MemoryCandidate.created_at)
        .limit(32)
        .with_for_update(skip_locked=True)
    )
    for row in rows:
        if row.target_id and session.get(MemoryTombstone, row.target_id):
            row.status = "deleted"
            continue
        if row.status == "pending":
            if row.expires_at <= now():
                row.status = "expired"
                pending = session.get(PendingAction, row.id)
                if pending:
                    pending.status, pending.version = "cancelled", pending.version + 1
                    pending.detail = {**pending.detail, "reason": "memory_confirmation_expired"}
                emit(session, row, "expired")
            continue
        if row.status == "publishing":
            job = session.get(MemoryJob, row.publication_id)
            if job and job.status in {"published", "failed"}:
                row.status = job.status
                emit(session, row, job.status, error=job.error)
            continue
        try:
            source_access(session, row)
        except DomainError as error:
            row.status = "restricted"
            emit(session, row, "failed", error=error.code)
            continue
        if "kind" not in row.content and not row.decision:
            row.content = {**row.content, "kind": "experience"}
            reopen(session, row, "旧版候选缺少逐条置信度判断，请复核")
            continue
        if not refresh_target(session, row):
            continue
        if row.kind == "preference":
            value = {k: row.content[k] for k in ("text", "conditions")}
            value.update(confidence=row.confidence, origin=row.origin, confirmed=bool(row.decision))
            saved = memory.write_preference(
                session,
                row.workspace_id,
                row.actor_id,
                row.content["key"],
                value,
                row.id,
                expected=row.expected_revision,
                candidate_id=row.id,
            )
            row.target_id, row.status = saved.logical_id, "published"
            emit(session, row, "published")
            continue
        if not memory.allowed_workspace(row.workspace_id):
            continue
        busy = session.scalar(
            select(MemoryJob.id)
            .where(MemoryJob.workspace_id == row.workspace_id, MemoryJob.status.in_(["pending", "running"]))
            .limit(1)
        )
        if busy:
            continue
        if not row.decision and row.content.get("snapshot", "") != snapshot(session, row.workspace_id):
            reopen(session, row, "工作区经验已变更，请重新核对")
            continue
        prior_source = {}
        validity = None
        if row.expected_revision:
            from datetime import datetime

            head = session.get(MemoryHead, row.target_id)
            try:
                previous = memory.vector_detail(session, head)
            except DomainError as error:
                if error.code != "memory_unavailable":
                    raise
                # An outage in one target collection must not abort other workspace writes.
                if row.reason != "向量服务不可用，等待重新核对":
                    row.reason = "向量服务不可用，等待重新核对"
                    emit(session, row, "waiting", error=error.code)
                continue
            if previous is None:
                row.status = "restricted"
                emit(session, row, "failed", error="memory_required_unavailable")
                continue
            if previous.get("valid_until"):
                validity = datetime.fromisoformat(previous["valid_until"])
            prior_source = {
                "previous_revision": row.expected_revision,
                "previous_source_event_id": previous.get("source_event_id"),
                "previous_events": previous.get("source", {}).get("events", []),
            }
        result = memory.enqueue(
            session,
            validity=validity,
            workspace=row.workspace_id,
            actor=row.actor_id,
            source_event=row.id,
            kind="experience",
            content=row.content,
            logical=row.target_id,
            expected=row.expected_revision,
            source={
                **prior_source,
                "confirmed": bool(row.decision),
                "confidence": row.confidence,
                "origin": row.origin,
                "candidate_id": str(row.id),
                "stream_id": str(row.stream_id),
                "events": row.content["source_event_ids"],
                "evidence_status": row.content["evidence_status"],
                "conditions": row.content["conditions"],
            },
        )
        row.status, row.publication_id = "publishing", result.id
        emit(session, row, "queued")


def visible(session, row, actor):
    require(row.actor_id == actor, "not_found", "记忆候选不存在")
    authorize(session, row.workspace_id, actor)
    if row.status == "deleted" or (row.target_id and session.get(MemoryTombstone, row.target_id)):
        return {"id": str(row.id), "version": row.version, "status": "deleted", "kind": row.kind}
    source_access(session, row)
    previous = None
    if row.status == "pending" and row.target_id:
        if row.kind == "preference":
            pref = current_preference(session, row.workspace_id, actor, row.content["key"])
            previous = pref.content if pref else None
        else:
            head = session.get(MemoryHead, row.target_id)
            if head and head.workspace_id == row.workspace_id and memory.allowed_workspace(row.workspace_id):
                original = memory.vector_detail(session, head)
                if original:
                    previous = prompts.body(original)
    return {
        "id": str(row.id),
        "version": row.version,
        "status": row.status,
        "content": row.content["text"],
        "previous": previous,
        "requires_edit": row.content.get("requires_edit", False),
        "scope": "workspace",
        "kind": row.kind,
        "key": row.content.get("key"),
        "origin": row.origin,
        "operation": row.operation,
        "expected_revision": row.expected_revision,
        "reason": row.reason,
        "fields": prompts.body(row.content),
        "confidence": row.confidence,
        "evidence_status": row.content["evidence_status"],
        "source_event_ids": row.content["source_event_ids"],
        "expires_at": row.expires_at.isoformat(),
    }


def generation_limits(row):
    # Only a versioned user decision can add at most one extra allocation per job.
    base = (int(os.getenv("FMA_MEMORY_MAX_CALLS", "16")),
            int(os.getenv("FMA_MEMORY_MAX_INPUT_BYTES", "256000")))
    changes = row.progress.get("budget_extensions", [])
    return tuple(limit + min(limit, sum(change[key] for change in changes))
                 for key, limit in zip(("calls", "input_bytes"), base))


def retry(session, ident, actor, *, attempts, additional_calls=0, additional_input_bytes=0):
    row = session.get(MemoryGenerationJob, ident, with_for_update=True, populate_existing=True)
    require(row and row.actor_id == actor, "not_found", "记忆作业不存在")
    authorize(session, row.workspace_id, actor)
    require(row.attempts == attempts, "stale_version", "记忆作业已重新执行")
    changes = row.progress.get("budget_extensions", [])
    extra = {"calls": additional_calls, "input_bytes": additional_input_bytes}
    if row.status == "pending":
        if any(extra.values()):
            require(changes and changes[-1]["attempts"] == attempts
                    and all(changes[-1][k] == v for k, v in extra.items()),
                    "state_conflict", "已提交不同的重试请求")
        return row
    require(row.status == "failed", "state_conflict", "只有失败作业可以重试")
    from types import SimpleNamespace

    source_access(
        session,
        SimpleNamespace(
            workspace_id=row.workspace_id,
            actor_id=actor,
            stream_id=row.stream_id,
            content={"source_event_ids": [str(row.source_id)]},
        ),
    )
    if any(extra.values()):
        require(row.kind == "distillation" and row.error == "memory_budget_exceeded"
                and not row.progress.get("migration"), "state_conflict", "只有额度耗尽的总结作业可追加额度")
        for key, limit in (("calls", int(os.getenv("FMA_MEMORY_MAX_CALLS", "16"))),
                           ("input_bytes", int(os.getenv("FMA_MEMORY_MAX_INPUT_BYTES", "256000")))):
            require(type(extra[key]) is int and 0 <= extra[key] <= limit - sum(c[key] for c in changes),
                    "invalid_argument", "累计追加不能超过原作业额度")
        changes = [*changes, {**extra, "actor": str(actor), "attempts": attempts, "at": now().isoformat()}]
        row.progress = {**row.progress, "budget_extensions": changes}
    calls, size = generation_limits(row)
    require(row.calls < calls and row.input_bytes + max(1, row.progress.get("next_input_bytes", 0)) <= size,
            "memory_budget_exceeded", "剩余额度无法处理下一分块，请明确追加额度")
    row.status, row.available_at, row.lease_until = "pending", now(), None
    # Deliberately retain calls, money and completed chunks. Retry never resets a budget.
    return row


def generation_status(session, workspace, actor):
    from finance_multiagent.infrastructure.persistence.models.memory_generation import SessionLogStream

    authorize(session, workspace, actor)
    jobs = list(
        session.scalars(
            select(MemoryGenerationJob)
            .where(MemoryGenerationJob.workspace_id == workspace, MemoryGenerationJob.actor_id == actor)
            .order_by(MemoryGenerationJob.created_at.desc())
            .limit(30)
        )
    )
    archives = session.scalars(
        select(SessionLogStream).where(
            SessionLogStream.workspace_id == workspace, SessionLogStream.id.in_({j.stream_id for j in jobs})
        )
    )
    return {
        "enabled": enabled(),
        "jobs": [
            {
                "id": str(j.id),
                "kind": j.kind,
                "status": j.status,
                "error": j.error,
                "attempts": j.attempts,
                "calls": j.calls,
                "input_bytes": j.input_bytes,
                "chunks_completed": j.progress.get("cursor", 0),
                "chunks_total": j.progress.get("chunks_total"),
                "partial": j.status == "failed" and j.progress.get("cursor", 0) > 0,
                "checkpoint_candidates": len(j.progress.get("candidates", [])),
                "call_limit": generation_limits(j)[0],
                "input_byte_limit": generation_limits(j)[1],
                "next_input_bytes": j.progress.get("next_input_bytes"),
                "comparison_calls": j.progress.get("comparison_calls", 0),
                "comparison_deferred": j.progress.get("comparison_deferred", 0),
            }
            for j in jobs
        ],
        "archives": [
            {"session_id": str(a.id), "pending_events": a.seq - a.archived_seq, "error": a.error}
            for a in archives
        ],
    }
