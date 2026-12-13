"""Bounded, checkpointed background inference; never resumes a business Agent."""

import asyncio
from datetime import timedelta
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from finance_multiagent.application.workspaces import memory_generation as service
from finance_multiagent.infrastructure.persistence import session_logs as logs
from finance_multiagent.infrastructure.persistence.models.memory_generation import (
    MemoryGenerationJob,
    SessionLogEntry,
    SessionLogStream,
)
from finance_multiagent.infrastructure.persistence.models.models import Plan, Turn
from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.harness.capabilities.memory.schemas import Intent, Extraction
from finance_multiagent.harness.capabilities.memory import intent, distillation, conflict, prompts
from finance_multiagent.harness.runtime.session_logs import chunks, encode
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError, require

log = logging.getLogger(__name__)


def store():
    return FileSessionLogs(os.getenv("FMA_SESSION_LOG_DIR", str(Path("data/session-logs").absolute())))


def claim(factory, job_id=None):
    with factory() as s:
        from finance_multiagent.application.operations.release import permit_work

        if not permit_work(s):
            return None
        query = select(MemoryGenerationJob).where(
            MemoryGenerationJob.available_at <= now(),
            or_(
                MemoryGenerationJob.status == "pending",
                (MemoryGenerationJob.status == "running") & (MemoryGenerationJob.lease_until < now()),
            ),
        )
        if job_id:
            query = query.where(MemoryGenerationJob.id == job_id)
        job = s.scalar(
            query.order_by(MemoryGenerationJob.created_at).limit(1).with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status, job.lease_token = "running", uuid4()
        job.lease_until, job.attempts = now() + timedelta(seconds=180), job.attempts + 1
        s.commit()
        return job


def owned(session, job):
    row = session.get(MemoryGenerationJob, job.id, with_for_update=True, populate_existing=True)
    require(
        row and row.status == "running" and row.lease_token == job.lease_token and row.lease_until > now(),
        "stale_lease",
        "记忆作业执行权已变化",
    )
    service.authorize(session, row.workspace_id, row.actor_id)
    return row


def event_batches(events, limit=16000):
    # Large content is processed in numbered excerpts, not silently truncated.
    expanded = []
    for event in events:
        if len(encode(event)) < limit // 2:
            expanded.append(event)
            continue
        body = json.dumps(event["payload"], ensure_ascii=False, allow_nan=False)
        for start in range(0, len(body), limit // 8):
            expanded.append(
                {
                    **event,
                    "payload": {
                        "excerpt": body[start : start + limit // 8],
                        "offset": start,
                        "total_characters": len(body),
                    },
                }
            )
    return list(chunks(expanded, limit))


def input_events(s, job, storage):
    source = s.get(SessionLogEntry, job.source_id)
    require(source is not None, "log_corrupt", "提炼来源事件不存在")
    origin = source.body
    stream = s.get(SessionLogStream, job.stream_id)
    if "end_seq" not in job.progress:
        end = source.seq
        if job.kind == "distillation":
            if origin.get("plan_id"):
                plan = s.get(Plan, UUID(origin["plan_id"]))
                require(
                    plan and plan.execution_status in {"SUCCEEDED", "FAILED", "CANCELLED"},
                    "log_pending",
                    "研究尚未结束",
                )
            if origin.get("turn_id"):
                turn = s.get(Turn, UUID(origin["turn_id"]))
                require(
                    turn and turn.status in {"succeeded", "failed", "cancelled"},
                    "log_pending",
                    "最终会话尚未收尾",
                )
            end = stream.seq
            unfinished = s.scalar(
                select(MemoryGenerationJob.id)
                .where(
                    MemoryGenerationJob.stream_id == job.stream_id,
                    MemoryGenerationJob.kind == "intent",
                    MemoryGenerationJob.status.in_(["pending", "running", "failed"]),
                    MemoryGenerationJob.source_id.in_(
                        select(SessionLogEntry.id).where(
                            SessionLogEntry.stream_id == job.stream_id, SessionLogEntry.seq <= end
                        )
                    ),
                )
                .limit(1)
            )
            require(not unfinished, "memory_consent_pending", "等待本次用户输入的记忆意图确认处理")
        require(stream.archived_seq >= end, "log_pending", "日志尚未追平")
        job.progress = {**job.progress, "end_seq": end, "cursor": 0, "candidates": []}
    values = logs.read(s, storage, job.stream_id, job.progress["end_seq"])
    if job.kind == "intent":
        # The latest input is authoritative; preceding visible outputs only resolve its referents.
        values = [e for e in values if e["seq"] <= source.seq and not e["type"].startswith("memory.")][-12:]
    elif origin.get("plan_id"):
        values = [
            e
            for e in values
            if e.get("plan_id") == origin["plan_id"]
            or (origin.get("turn_id") and e.get("turn_id") == origin["turn_id"])
        ]
    else:
        values = [e for e in values if e.get("turn_id") == origin.get("turn_id")]
    values = [e for e in values if not e["type"].startswith("memory.")]
    require(values, "log_corrupt", "提炼范围没有执行事件")
    service.source_access(
        s,
        SimpleNamespace(
            workspace_id=job.workspace_id,
            actor_id=job.actor_id,
            stream_id=job.stream_id,
            content={"source_event_ids": [e["event_id"] for e in values]},
        ),
    )
    return values, origin


def complete(job, schema, prompt, values):
    from finance_multiagent.application.runtime import chat_model
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.harness.runtime.model_calls import ModelGateway
    from finance_multiagent.harness.capabilities.retry_fallback.policy import RetryPolicy
    from finance_multiagent.harness.core.contracts import ModelRequest, RunContext, RuntimeContext

    backend = chat_model("standard", max_retries=0, timeout=90)
    ledger = ModelBudget(job.workspace_id, "memory." + job.kind, job_id=job.id)
    ledger.background_limits = {
        "job_cost": os.getenv("FMA_MEMORY_JOB_COST_CNY", "1"),
        "daily_cost": os.getenv("FMA_MEMORY_DAILY_COST_CNY", "10"),
    }
    request = ModelRequest(
        messages=[{"role": "user", "content": json.dumps(values, ensure_ascii=False)}],
        tools=[],
        system_prompt=prompt,
        response_schema=schema.model_json_schema(),
        max_output_tokens=4096,
    )
    gateway = ModelGateway(
        backend, ledger=ledger, tier="standard", window=64000, retry=RetryPolicy(max_attempts=1)
    )
    context = RuntimeContext(
        RunContext(str(job.workspace_id), str(job.actor_id), str(job.id), str(job.id), "memory")
    )

    async def bounded():
        return await asyncio.wait_for(gateway.complete(request, context), timeout=100)

    result = asyncio.run(bounded())
    require(result.finish_reason == "stop", "memory_model_invalid", "记忆提炼输出未完成")
    return schema.model_validate(result.structured).model_dump(mode="json")


def compare(factory, job, value, model):
    """Provider calls run outside database locks. All model calls use the original job ledger."""
    with factory() as s:
        row = owned(s, job)
        service.source_access(
            s,
            SimpleNamespace(
                workspace_id=row.workspace_id, actor_id=row.actor_id, stream_id=row.stream_id, content=value
            ),
        )
        snapshot = service.snapshot(s, job.workspace_id)
    if not snapshot:
        return {"snapshot": snapshot}
    if not service.memory.allowed_workspace(job.workspace_id):
        return {"relation": "unavailable"}
    try:
        hits = service.memory.semantic_lookup(job.workspace_id, job.actor_id, prompts.embedding_text(value))
    except DomainError as exc:
        if exc.code not in {"memory_unavailable", "embedding_unavailable", "embedding_contract"}:
            raise
        return {"relation": "unavailable", "reason": exc.code}
    for hit in hits:
        if conflict.identical(value, hit):
            return {
                "relation": "duplicate",
                "target": hit["id"],
                "revision": hit["revision"],
                "snapshot": snapshot,
            }
    if not hits:
        return {"relation": "unavailable"}
    data = {"new": prompts.body(value), "history": [prompts.body(h) for h in hits]}
    with factory() as s:
        row = owned(s, job)
        row.lease_until = now() + timedelta(seconds=180)
        calls, size = service.generation_limits(row)
        required = row.progress.get("remaining_extraction", {})
        if (row.calls + 1 + required.get("calls", 0) > calls
                or row.input_bytes + len(encode(data)) + required.get("input_bytes", 0) > size):
            return {"relation": "unavailable", "reason": "memory_budget_exceeded"}
        row.calls += 1
        row.input_bytes += len(encode(data))
        row.progress = {**row.progress, "comparison_calls": row.progress.get("comparison_calls", 0) + 1}
        s.commit()
    try:
        result = conflict.Comparison.model_validate(model(job, conflict.Comparison, conflict.PROMPT, data))
    except DomainError as exc:
        if exc.code not in {"memory_budget_exceeded", "budget_exceeded"}:
            raise
        return {"relation": "unavailable", "reason": exc.code}
    return {**conflict.resolve(result, hits), "snapshot": snapshot}


def run_one(factory, storage, model=complete, *, job_id=None):
    job = claim(factory, job_id)
    if job is None:
        return False
    try:
        with factory() as s:
            row = owned(s, job)
            events, origin = input_events(s, row, storage)
            batches = event_batches(events)
            incomplete = job.kind == "intent" and len(batches) > 1
            if incomplete:
                # Preserve the full archive, but require confirmation for a partial inference view.
                batches = [batches[-1]]
            cursor = row.progress["cursor"]
            require(cursor < len(batches), "memory_state_invalid", "提炼进度不一致")
            values = {
                "events": batches[cursor],
                "latest_user_event_id": str(job.source_id) if job.kind == "intent" else None,
                "context_incomplete": incomplete,
            }
            migration = row.progress.get("migration")
            if migration:
                from .memory_migration import migration_input
                from finance_multiagent.harness.runtime.session_logs import sanitize

                values["legacy_content"] = sanitize(migration_input(s, row))
            # Size the exact serialized inputs. Conflict checks can spend only the surplus.
            sizes = [len(encode(values))] + [
                len(encode({**values, "events": batch})) for batch in batches[cursor + 1:]
            ]
            row.progress = {
                **row.progress, "chunks_total": len(batches), "next_input_bytes": sizes[0],
                "remaining_extraction": {"calls": len(sizes) - 1, "input_bytes": sum(sizes[1:])},
            }
            calls, size = service.generation_limits(row)
            if row.calls >= calls or row.input_bytes + sizes[0] > size:
                row.error, row.status, row.lease_until = "memory_budget_exceeded", "failed", None
                s.commit()
                return True
            row.calls += 1
            row.input_bytes += sizes[0]
            s.commit()
        schema = Intent if job.kind == "intent" else Extraction
        prompt = intent.PROMPT if job.kind == "intent" else distillation.PROMPT
        if migration:
            prompt += "\n仅结构化 legacy_content 中的一条旧经验。只返回一条 experience 或空列表。没有依据的字段写未记录。不可创建偏好或虚构事实。"
        answer = schema.model_validate(model(job, schema, prompt, values))
        candidates = distillation.validate_candidates(
            answer.candidates, {e["event_id"] for e in batches[cursor]}
        )
        comparisons = {}
        if migration:
            require(
                len(candidates) <= 1 and all(v.kind == "experience" for v in candidates),
                "memory_model_invalid",
                "旧经验重提炼只能返回单条研究经验",
            )
            for candidate in candidates:
                candidate.evidence_status = "unverified"
        elif job.kind != "intent" or (answer.detected and not answer.denied):
            for candidate in candidates:
                if candidate.kind == "experience":
                    item = candidate.model_dump(mode="json")
                    comparisons[service.content_id(item)] = compare(factory, job, item, model)
        with factory() as s:
            row = owned(s, job)
            # Recheck authorization after the model call, including concurrent revocation.
            service.source_access(
                s,
                SimpleNamespace(
                    workspace_id=row.workspace_id,
                    actor_id=row.actor_id,
                    stream_id=row.stream_id,
                    content={"source_event_ids": [e["event_id"] for e in events]},
                ),
            )
            # Old partial jobs retain their cursor, costs and sources. Unscored excerpts require review.
            prior = [{"kind": "experience", "confidence": 0.0, **item} for item in row.progress["candidates"]]
            accumulated = [*prior, *[c.model_dump(mode="json") for c in candidates]]
            deferred = sum(item.get("reason") in {"memory_budget_exceeded", "budget_exceeded"}
                           for item in comparisons.values())
            comparisons = {**row.progress.get("comparisons", {}), **comparisons}
            row.progress = {
                **row.progress,
                "comparisons": comparisons,
                "cursor": cursor + 1,
                "next_input_bytes": sizes[1] if len(sizes) > 1 else 0,
                "comparison_deferred": row.progress.get("comparison_deferred", 0) + deferred,
                "candidates": accumulated,
                "reason": answer.reason,
                "failures": 0,
            }
            if cursor + 1 == len(batches):
                outcomes = []
                limits = row.progress.get("thresholds") or service.thresholds()
                active = job.kind == "intent"
                if active and not accumulated and (answer.denied or answer.detected):
                    status = "rejected" if answer.denied else "pending"
                    service.propose(
                        s,
                        workspace=row.workspace_id,
                        actor=row.actor_id,
                        source=row.source_id,
                        stream=row.stream_id,
                        value={
                            "text": "请明确填写希望保存的经验",
                            "situation": "",
                            "action": "",
                            "outcome": "",
                            "conditions": "",
                            "source_event_ids": [str(row.source_id)],
                            "evidence_status": "unverified",
                        },
                        status=status,
                        confidence=answer.confidence,
                        origin=job.kind,
                        requires_edit=True,
                        reason=answer.reason,
                    )
                    outcomes.append(status)
                user_events = {
                    e["event_id"]
                    for e in events
                    if e["type"]
                    in {
                        "user.message",
                        "turn.queued",
                        "turn.steer_received",
                        "supplement.received",
                        "plan.created",
                    }
                    and e["actor_id"] == str(job.actor_id)
                }
                for value in distillation.validate_candidates(accumulated, {e["event_id"] for e in events}):
                    score = min(value.confidence, answer.confidence) if active else value.confidence
                    explicit = active and answer.explicit
                    status = intent.disposition(
                        detected=not active or answer.detected,
                        confidence=score,
                        explicit=explicit,
                        ambiguous=incomplete or (active and answer.ambiguous),
                        denied=active and answer.denied,
                        threshold=limits[value.kind],
                    )
                    if status == "skipped":
                        continue
                    if active and str(row.source_id) not in value.source_event_ids:
                        value.source_event_ids = [str(row.source_id), *value.source_event_ids[:31]]
                    if value.kind == "preference" and not set(value.source_event_ids) <= user_events:
                        outcomes.append("invalid_preference_source")
                        log.warning("Rejected non-user preference source for memory job %s", row.id)
                        continue
                    reason = "低于自动写入阈值" if score < limits[value.kind] else answer.reason
                    comparison = comparisons.get(service.content_id(value.model_dump(mode="json")))
                    if migration:
                        migration_input(s, row)
                        status = "pending"
                        comparison = {
                            "relation": "migration",
                            "target": migration["logical_id"],
                            "revision": migration["revision"],
                            "snapshot": service.snapshot(s, row.workspace_id),
                            "reason": "旧经验重新提炼，请核对原文与执行效果",
                        }
                    candidate = service.propose(
                        s,
                        workspace=row.workspace_id,
                        actor=row.actor_id,
                        source=row.source_id,
                        stream=row.stream_id,
                        value=value.model_dump(mode="json"),
                        status=status,
                        confidence=score,
                        origin=job.kind,
                        explicit=explicit,
                        reason=reason,
                        comparison=comparison,
                    )
                    outcomes.append(candidate.status)
                row.progress = {**row.progress, "dispositions": outcomes}
                row.status = (
                    "completed" if any(v != "invalid_preference_source" for v in outcomes) else "skipped"
                )
            else:
                row.status = "pending"
            row.lease_until = None
            row.error = None
            row.available_at = now()
            s.commit()
    except Exception as error:
        code = getattr(error, "code", type(error).__name__)
        # Locate validation failures without logging source text or model output.
        frame = error.__traceback__
        while frame.tb_next is not None:
            frame = frame.tb_next
        log.warning("Memory generation %s failed (%s) at %s:%d",
                    job.id, code, frame.tb_frame.f_code.co_name, frame.tb_lineno)
        with factory() as s:
            row = s.get(MemoryGenerationJob, job.id, with_for_update=True)
            if row.status == "running" and row.lease_token == job.lease_token:
                waiting = code in {"log_pending", "memory_consent_pending"}
                failures = row.progress.get("failures", 0) + (0 if waiting else 1)
                row.progress = {**row.progress, "failures": failures}
                retry = waiting or (
                    failures < 3 and code in {"ConnectionError", "TimeoutError", "upstream_unavailable"}
                )
                row.status = "pending" if retry else "failed"
                row.error, row.lease_until = code, None
                row.available_at = now() + timedelta(seconds=10 if waiting else 2 ** min(failures, 8))
                s.commit()
    return True


def tick():
    factory = session_factory()
    storage = store()
    if logs.enabled():
        logs.archive_one(factory, storage)
    if service.enabled():
        require(logs.enabled(), "configuration_error", "记忆生成必须启用执行日志")
        with factory() as s:
            service.schedule(s)
            service.publish_ready(s)
            s.commit()
        run_one(factory, storage)
