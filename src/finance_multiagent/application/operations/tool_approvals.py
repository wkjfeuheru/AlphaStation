"""Approval transactions share the existing plan lease, audit and outbox."""
from uuid import UUID

from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research.ownership import owned_scope


def decide(session, identity, actor, *, approved, expected_version, request_id=None):
    row = session.get(ToolApproval, identity)
    require(row is not None, "not_found", "工具审批不存在")
    plan = root.locked(session, row.plan_id)
    from finance_multiagent.application.accounts.access import can_access_workspace
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    require(actor.status == "active" and actor.id == row.user_id and
            can_access_workspace(actor, session.get(Workspace, row.workspace_id)) and root.authorized(session, plan),
            "permission_denied", "当前无权审批此调用")
    row = session.get(ToolApproval, identity, with_for_update=True, populate_existing=True)
    status = "approved" if approved else "rejected"
    if row.status in {"approved", "rejected"}:
        require(row.status == status and expected_version == row.version - 1,
                "idempotency_conflict", "同一审批已有不同决定")
        return row
    require(row.status == "pending" and row.version == expected_version, "stale_version", "审批版本已改变")
    require(row.expires_at > now(), "approval_expired", "审批已过期")
    require(plan.execution_status not in {"CANCELLED", "CANCELLING", "FAILED", "SUCCEEDED"} and
            row.plan_version == plan.plan_version, "approval_not_pending", "运行已停止或计划版本已改变")
    if row.task_id:
        task = session.get(Task, row.task_id, populate_existing=True)
        require(task and task.task_version == row.task_version and task.status not in {"CANCELLED", "CANCELLING", "FAILED", "SUCCEEDED"},
                "approval_not_pending", "子任务已停止或版本已改变")
    row.status, row.version, row.decided_at, row.decided_by = status, row.version + 1, now(), actor.id
    pending = session.get(PendingAction, row.id, with_for_update=True)
    pending.status, pending.version = "resolved", pending.version + 1
    from finance_multiagent.infrastructure.events.outbox import enqueue
    enqueue(session, "harness.approval_decided", {"approval_id": str(row.id)})
    from finance_multiagent.application.operations.audit import record
    record(session, workspace_id=row.workspace_id, actor=actor, action="tool.approval." + status,
           target_type="tool_approval", target_id=row.id, detail={"tool": row.tool, "signature": row.signature}, request_id=request_id)
    root.emit(session, plan.id, "tool.approval_decided", {"action_id": encode_id("pa", row.id), "decision": status})
    return row


def resume(session, event):
    row = session.get(ToolApproval, UUID(event.payload["approval_id"]))
    require(row is not None and row.status in {"approved", "rejected"}, "approval_not_pending", "审批决定不可恢复")
    plan = root.locked(session, row.plan_id)
    if plan.plan_version != row.plan_version or plan.execution_status in {"CANCELLED", "CANCELLING", "FAILED", "SUCCEEDED"}:
        return
    if row.task_id:
        task = session.get(Task, row.task_id, with_for_update=True, populate_existing=True)
        if task.task_version != row.task_version or task.status in {"CANCELLED", "CANCELLING", "FAILED", "SUCCEEDED"}:
            return
        if task.status == "RUNNING":
            raise DomainError("approval_resume_pending", "等待子任务检查点提交", retryable=True)
        if task.status == "WAITING" and task.waiting_reason == "tool_approval":
            from finance_multiagent.application.research.planning import transition
            transition(session, task, "READY")
        return
    wait = (plan.orchestration or {}).get("wait") or {}
    if plan.execution_status == "RUNNING":
        raise DomainError("approval_resume_pending", "等待执行检查点提交", retryable=True)
    if plan.execution_status == "WAITING" and wait.get("approval_id") == str(row.id):
        plan.orchestration = {**plan.orchestration, "wait": None}
        root.resume(session, plan.id)




def request_scope(session, owner, context):
    plan, task, _, _ = owned_scope(session, owner)
    require(str(plan.workspace_id) == context.run.workspace_id, "permission_denied", "审批工作区不匹配")
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    expected_actor = (plan.root_spec or {}).get("initiator_id") or str(session.get(Workspace, plan.workspace_id).owner_id)
    require(context.run.user_id == expected_actor, "permission_denied", "审批身份不属于当前运行")
    return plan, task, None, None
