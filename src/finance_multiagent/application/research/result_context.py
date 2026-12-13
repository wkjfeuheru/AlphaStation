"""Authorized result snapshots for model views; scheduling keeps full observations."""
import hashlib

from sqlalchemy import select

from finance_multiagent.harness.capabilities.subagent.results import project_tasks, result_bytes
from finance_multiagent.infrastructure.persistence.models.models import Artifact, Task, TaskRun
from finance_multiagent.application.provenance.evidence import run_content, require_artifact_access
from finance_multiagent.application.delivery.artifacts import write_artifact
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import decode_id, encode_id


def task_views(session, plan, tasks, limits, *, budget=None):
    """Caller holds the plan lock and commits only artifact/event additions."""
    references = {}
    for item in tasks:
        if item.get("result") is None:
            continue
        task = session.get(Task, decode_id("tk", item["id"]))
        require(task and task.plan_id == plan.id and task.task_version == item["version"],
                "stale_execution", "子任务结果版本已变化")
        run = session.get(TaskRun, task.current_task_run_id) if task.current_task_run_id else None
        require(run and run.status == "succeeded", "stale_execution", "子任务结果尚未提交")
        authorized = run_content(session, run, run.output_ports)
        require(authorized == item["result"], "stale_execution", "子任务结果或来源权限已变化")
        if authorized != run.output_ports:
            continue  # The redacted availability marker remains in the model view.
        port = "agent-result/" + run.id.hex
        logical = f"{task.id.hex}/{port}"
        raw = result_bytes(run.output_ports)
        require(len(raw) <= 32 * 1024 * 1024, "context_overflow", "历史子任务结果超过产物限制")
        fingerprint = hashlib.sha256(raw).hexdigest()
        prior = session.scalar(select(Artifact).where(Artifact.workspace_id == plan.workspace_id,
                               Artifact.logical_id == logical, Artifact.is_current.is_(True)))
        if prior:
            require(prior.task_run_id == run.id and prior.sha256 == fingerprint,
                    "idempotency_conflict", "子任务结果快照与已提交结果不一致")
            require_artifact_access(session, prior)
            reference = encode_id("art", prior.id)
        else:
            reference = write_artifact(session, plan, task, run, port, raw,
                                       kind="file", mime="application/json")["artifact_id"]
            session.flush()
            from .root_state import emit
            emit(session, plan.id, "subagent.result.snapshot", {
                "task_id": item["id"], "task_version": item["version"],
                "result_ref": reference, "bytes": len(raw), "policy_version": limits.version})
        references[item["id"]] = reference
    return project_tasks(tasks, references, limits, budget=budget)


def root_financial_facts(session, plan, references, limit=16):
    """Only return authorized cells, including after a repair or checkpoint resume."""
    from finance_multiagent.application.provenance.evidence import access_state
    from finance_multiagent.application.sources.financial_facts import preview
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    if not references:
        return []
    parents = [decode_id("prv", ref) for ref in references]
    items = session.scalars(select(EvidenceItem).where(EvidenceItem.workspace_id == plan.workspace_id,
        EvidenceItem.plan_id == plan.id, EvidenceItem.provenance_id.in_(parents),
        EvidenceItem.metadata_json["financial_facts"].is_not(None))
        .order_by(EvidenceItem.created_at.desc(), EvidenceItem.ordinal).limit(limit * 2))
    result, access = [], {}
    for item in items:
        if item.provenance_id not in access:
            access[item.provenance_id] = access_state(session, item.provenance_id)
        if access[item.provenance_id] == "available":
            result.extend(preview([item.metadata_json], [encode_id("ev", item.id)], limit - len(result)))
            if len(result) >= limit:
                break
    return result
