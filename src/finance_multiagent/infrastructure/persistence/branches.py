"""Branch lease lookup; authorization remains an injected research policy."""
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.harness.runtime.leases import check_branch
from .roots import locked


def guard(session, owner, *, authorized, settle=False):
    plan = locked(session, owner["plan_id"])
    task = session.get(Task, owner["task_id"], populate_existing=True)
    run = session.get(TaskRun, owner["run_id"], populate_existing=True)
    task_view = {name: getattr(task, name) for name in ('id', 'plan_id', 'current_task_run_id', 'status', 'task_version')} if task else None
    run_view = {name: getattr(run, name) for name in ('id', 'task_id', 'status', 'lease_token', 'lease_epoch', 'task_version', 'lease_expires_at')} if run else None
    check_branch(owner, {"id": plan.id}, task_view, run_view, settle=settle, now=now)
    if not settle:
        require(not plan.pause_requested and plan.execution_status not in {"CANCELLING", "CANCELLED"}
                and authorized(session, plan), "permission_denied", "研究暂停、取消或权限已撤销")
    return plan, task, run
