"""Execution tickets, scoped input snapshots and verified output publication."""
import base64
from datetime import timedelta
import hashlib
import json
import mimetypes
import os

from sqlalchemy import func, select, text

from finance_multiagent.db.models import Plan, Task
from finance_multiagent.db.sandbox import SandboxExecution
from ..core.ids import new_uuid
from finance_multiagent.services import root_execution as root, sandbox_client as broker, subagents
from ..core.clock import now
from finance_multiagent.services.execution_state import TERMINAL
from finance_multiagent.services.sandbox_contract import INPUT_BYTES, MAX_QUEUE_SECONDS, OUTPUT_BYTES, policy
from finance_multiagent.services.task_graph import digest, require


def setting(key, default, upper):
    return max(1, min(upper, int(os.getenv("FMA_S4_" + key, str(default)))))


def public(row):
    return {"id":str(row.id), "language":row.language, "status":row.status, "error":row.error,
            "task_version":row.task_version, "started_at":row.started_at, "ended_at":row.ended_at,
            "deadline":row.deadline, "queue_deadline":row.queue_deadline}


def event(session, row):
    root.emit(session, row.plan_id, "sandbox.status_changed", {"execution_id":str(row.id), "task_id":str(row.task_id),
        "task_run_id":str(row.task_run_id) if row.task_run_id else None, "status":row.status,
        "language":row.language, "reason":row.error})


def change(session, row, status, error=None):
    if row.status == status and row.error == error:
        return
    row.status, row.error = status, error
    if status in {"succeeded", "failed", "cancelled", "interrupted"}:
        from .storage_recovery import enqueue as enqueue_cleanup
        enqueue_cleanup(session, row.id, "sandbox")
        row.ended_at = now()
    session.flush()
    event(session, row)


def prior(session, task, logical):
    return session.scalar(select(SandboxExecution).where(SandboxExecution.task_id == task.id,
        SandboxExecution.task_version == task.task_version, SandboxExecution.logical_id == logical)
        .order_by(SandboxExecution.queued_at.desc(), SandboxExecution.id.desc()).limit(1))


def enqueue(session, task, language, logical, fingerprint, program, contracts, image, *, run=None, parent=None):
    stamp = now()
    row = SandboxExecution(id=new_uuid(), workspace_id=task.workspace_id, plan_id=task.plan_id,
        task_id=task.id, task_version=task.task_version, task_run_id=run.id if run else None,
        parent_id=parent.id if parent else None, logical_id=logical, language=language, status="queued",
        slots=0 if parent else (program.slots if language == "javascript" else 1),
        code_hash=digest(program.code), stage_hash=fingerprint, source_ref={},
        configuration={"parameters":program.parameters, "assumptions":program.assumptions,
                       "image":image, "protocol_version":1, "contracts":contracts,
                       "required_outputs":program.required_outputs, "input_refs":program.input_refs,
                       "limits": policy(language).__dict__},
        queued_at=stamp, queue_deadline=stamp+timedelta(seconds=setting("QUEUE_SECONDS", MAX_QUEUE_SECONDS, MAX_QUEUE_SECONDS)))
    session.add(row)
    session.flush()
    event(session, row)
    return row


def lock_capacity(session):
    session.execute(text("SELECT pg_advisory_xact_lock(40212, 11)"))


def queued_count(session):
    return session.scalar(queued(select(func.count()).select_from(SandboxExecution)))


def queued(statement):
    return statement.join(Task, Task.id == SandboxExecution.task_id).join(Plan, Plan.id == SandboxExecution.plan_id).where(
        SandboxExecution.status == "queued", SandboxExecution.queue_deadline > now(),
        SandboxExecution.task_version == Task.task_version, Task.status.not_in(TERMINAL | {"CANCELLING"}),
        Plan.pause_requested.is_(False), Plan.execution_status.not_in(TERMINAL | {"CANCELLING"}))


def reserve(session, row):
    lock_capacity(session)
    if row.queue_deadline <= now():
        change(session, row, "failed", "sandbox_capacity")
        return False
    if row.parent_id:
        parent = session.get(SandboxExecution, row.parent_id)
        require(parent and parent.status == "running" and parent.slots == 2 and parent.deadline > now(),
                "permission_denied", "主沙箱未为 Python 保留执行资源")
        busy = session.scalar(select(SandboxExecution.id).where(SandboxExecution.parent_id == parent.id,
            SandboxExecution.status.in_(["reserved","running"])).limit(1))
        if busy:
            return False
    else:
        active = list(session.execute(select(SandboxExecution.plan_id, SandboxExecution.workspace_id, SandboxExecution.slots)
            .where(SandboxExecution.status.in_(["reserved","running"]), SandboxExecution.slots > 0)))
        hard = setting("GLOBAL_SLOTS", 4, 64)
        per_workspace = setting("WORKSPACE_SLOTS", 2, 64)
        require(row.slots <= min(hard, per_workspace, 2), "sandbox_capacity", "配置无法满足阶段所需的沙箱槽位")
        def fits(candidate):
            return (sum(r.slots for r in active) + candidate.slots <= hard
                    and sum(r.slots for r in active if r.workspace_id == candidate.workspace_id) + candidate.slots <= per_workspace
                    and sum(r.slots for r in active if r.plan_id == candidate.plan_id) + candidate.slots <= 2)
        if not fits(row):
            return False
        earlier = session.scalars(queued(select(SandboxExecution)).where(
            SandboxExecution.parent_id.is_(None), SandboxExecution.queued_at < row.queued_at))
        if any(fits(candidate) for candidate in earlier):
            return False
    change(session, row, "reserved")
    return True


def bindings(session, plan, refs):
    frozen = []
    for ref in dict.fromkeys(refs):
        kind, row = subagents.material(session, plan, ref)
        if kind=="ev":
            fingerprint = row.metadata_json.get("content_hash")
        else:
            fingerprint = row.result_hash if kind=="prv" else row.sha256
        require(fingerprint, "input_fingerprint_mismatch", "材料缺少可校验指纹")
        size = None if kind in {"prv","ev"} else row.size_bytes
        require(size is None or size <= INPUT_BYTES, "payload_too_large", "冻结材料超过沙箱输入限制")
        frozen.append((ref, fingerprint))
    return frozen


def materialize(session, plan, frozen):
    from finance_multiagent.data.registry import read_provenance_result
    from finance_multiagent.services.artifact_content import read_artifact
    from finance_multiagent.services.workspace_files import verified_stream

    files, index, remaining = {}, {}, INPUT_BYTES
    for num, (ref, fingerprint) in enumerate(frozen, 1):
        kind, row = subagents.material(session, plan, ref)
        name = f"material-{num}"
        if kind == "prv":
            require(row.result_hash == fingerprint, "input_fingerprint_mismatch", "证据内容已变化")
            raw = json.dumps(read_provenance_result(session, row), ensure_ascii=False, allow_nan=False).encode()
        elif kind=="ev":
            from finance_multiagent.provenance.evidence import read_item
            require(row.metadata_json.get("content_hash")==fingerprint,"input_fingerprint_mismatch","证据内容已变化")
            raw = json.dumps(read_item(session,row),ensure_ascii=False,allow_nan=False).encode()
        elif kind == "art":
            require(row.sha256 == fingerprint, "input_fingerprint_mismatch", "产物内容已变化")
            raw = read_artifact(row)
        else:
            with verified_stream(session, plan.workspace_id, ref, fingerprint) as (_, stream):
                raw = stream.read(remaining + 1)
        require(len(raw) <= remaining, "payload_too_large", "冻结材料超过沙箱输入限制")
        files[name], index[ref] = base64.b64encode(raw).decode(), name
        remaining -= len(raw)
    return index, files


def verified_outputs(row, snapshot):
    required = row.configuration["required_outputs"]
    content = {}
    missing = []
    remaining = OUTPUT_BYTES
    for name in required:
        info = snapshot["files"].get(name)
        if info is None:
            missing.append(name)
            continue
        require(0 <= info["bytes"] <= remaining, "payload_too_large", "沙箱输出超过存储限额")
        data = broker.request("GET", f"executions/{row.id}/files/{name}", binary=True)
        require(len(data) == info["bytes"] and hashlib.sha256(data).hexdigest() == info["sha256"],
                "input_fingerprint_mismatch", "沙箱产物未通过内容校验")
        remaining -= len(data)
        content[name] = data
    return content, missing


def write_outputs(session, plan, task, run, row, result, content):
    from finance_multiagent.services.plan_executor import write_artifact

    from finance_multiagent.provenance import evidence
    refs = [*row.configuration["input_refs"], *result.get("provenance_ids", []), *evidence.material_refs(run.resolved_inputs)]
    receipts = evidence.source_receipts(session, refs, plan.workspace_id)
    evidence.require_receipts(session, receipts)
    artifacts = [write_artifact(session, plan, task, run, f"sandbox/{row.id}/{name}", data,
                kind="file",
                mime=mimetypes.guess_type(name)[0] or "application/octet-stream")
                 for name, data in content.items()]
    from finance_multiagent.db.knowledge import CalculationRecord
    record = session.get(CalculationRecord,row.id)
    metadata = {"parameters":row.configuration.get("parameters"), "assumptions":row.configuration.get("assumptions"),
                "language":row.language,"input_refs":list(dict.fromkeys(refs)),
                "input_fingerprint":row.stage_hash,"code_ref":row.source_ref,
                "environment":row.configuration["image"],"output_refs":artifacts,
                "provenance_ids":receipts}
    if record is None:
        session.add(CalculationRecord(execution_id=row.id,workspace_id=plan.workspace_id,
                                     plan_id=plan.id,task_run_id=run.id,metadata_json=metadata,created_at=now()))
    return {**result, "provenance_ids":receipts, "artifact_refs": artifacts, "source_ref":row.source_ref,
            "execution_id":str(row.id)}
