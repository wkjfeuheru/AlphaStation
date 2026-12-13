"""Fenced ownership lookup shared by execution service adapters."""
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from finance_multiagent.shared.errors import require
from finance_multiagent.application.research import root_state as root


def owned_scope(session, owner, row_id=None, *, settle=False):
    if "task_id" in owner:
        from finance_multiagent.application.research.branches import guard
        plan, task, run = guard(session, owner, settle=settle)
        version = run.task_version
    else:
        from types import SimpleNamespace
        plan, run = root.guard(session, owner, cancelling=settle)
        version = plan.plan_version
        task = SimpleNamespace(id=plan.id, plan_id=plan.id, workspace_id=plan.workspace_id,
            task_version=version, root_execution=True, profile="leader", kind="root",
            status=plan.execution_status, brief={})
    row = session.get(SandboxExecution, row_id, populate_existing=True) if row_id else None
    if row_id:
        require(row and row.plan_id == plan.id and row.task_version == version and
                row.task_id == (task.id if "task_id" in owner else None),
                "stale_execution", "程序执行不属于当前运行版本")
    return plan, task, run, row

