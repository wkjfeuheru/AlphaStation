"""Execution tickets, scoped input snapshots and verified output publication."""
from datetime import timedelta
import os

from sqlalchemy import and_, or_, func, select, text

from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.tasks import TERMINAL
from finance_multiagent.harness.ports.sandbox import MAX_QUEUE_SECONDS
from finance_multiagent.infrastructure.sandbox.wire import policy
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


_emit = _cleanup = None


def configure(*, emit, cleanup):
    global _emit, _cleanup
    _emit, _cleanup = emit, cleanup


def setting(key, default, upper):
    return max(1, min(upper, int(os.getenv("FMA_S4_" + key, str(default)))))



def public(row):
    return {"id":str(row.id), "language":row.language, "status":row.status, "error":row.error,
            "task_version":row.task_version, "started_at":row.started_at, "ended_at":row.ended_at,
            "deadline":row.deadline, "queue_deadline":row.queue_deadline}



def event(session, row):
    _emit(session, row.plan_id, "sandbox.status_changed", {"execution_id":str(row.id), "task_id":str(row.task_id),
        "task_run_id":str(row.task_run_id) if row.task_run_id else None, "status":row.status,
        "language":row.language, "reason":row.error})



def change(session, row, status, error=None):
    if row.status == status and row.error == error:
        return
    row.status, row.error = status, error
    if status in {"succeeded", "failed", "cancelled", "interrupted"}:
        _cleanup(session, row.id, "sandbox")
        row.ended_at = now()
    session.flush()
    event(session, row)



def prior(session, task, logical):
    is_root = getattr(task, "root_execution", False)
    return session.scalar(select(SandboxExecution).where(
        SandboxExecution.plan_id == task.plan_id,
        SandboxExecution.task_id == (None if is_root else task.id),
        SandboxExecution.task_version == task.task_version, SandboxExecution.logical_id == logical)
        .order_by(SandboxExecution.queued_at.desc(), SandboxExecution.id.desc()).limit(1))



def enqueue(session, task, language, logical, fingerprint, program, contracts, image, *, run=None, parent=None):
    stamp = now()
    row = SandboxExecution(id=new_uuid(), workspace_id=task.workspace_id, plan_id=task.plan_id,
        task_id=None if getattr(task, "root_execution", False) else task.id, task_version=task.task_version,
        task_run_id=run.id if run and not getattr(task, "root_execution", False) else None,
        plan_run_id=run.id if run and getattr(task, "root_execution", False) else None,
        parent_id=parent.id if parent else None, logical_id=logical, language=language, status="queued",
        slots=0 if parent else (program.slots if language == "javascript" else 1),
        code_hash=digest(program.code), stage_hash=fingerprint, source_ref={},
        configuration={"parameters":program.parameters, "assumptions":program.assumptions,
                       "image":image, "protocol_version":1, "contracts":contracts,
                       "required_outputs":program.required_outputs, "input_refs":program.input_refs,
                       "limits": policy(language).__dict__, "program": program.model_dump(mode="json")},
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
    return statement.outerjoin(Task, Task.id == SandboxExecution.task_id).join(Plan, Plan.id == SandboxExecution.plan_id).where(
        SandboxExecution.status == "queued", SandboxExecution.queue_deadline > now(),
        or_(and_(SandboxExecution.task_id.is_(None), SandboxExecution.task_version == Plan.plan_version),
            and_(SandboxExecution.task_version == Task.task_version, Task.status.not_in(TERMINAL | {"CANCELLING"}))),
        Plan.pause_requested.is_(False), Plan.execution_status.not_in(TERMINAL | {"CANCELLING"}))



def check_capacity(slots):
    hard = setting("GLOBAL_SLOTS", 4, 64)
    per_workspace = setting("WORKSPACE_SLOTS", 2, 64)
    require(slots <= min(hard, per_workspace, 2), "sandbox_capacity", "配置无法满足阶段所需的沙箱槽位")
    return hard, per_workspace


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
        hard, per_workspace = check_capacity(row.slots)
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

