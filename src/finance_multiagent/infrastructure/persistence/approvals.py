"""Approval transactions share the existing plan lease, audit and outbox."""
from datetime import timedelta
from uuid import UUID
from sqlalchemy import select

from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
from finance_multiagent.infrastructure.persistence.session import session_factory


class ApprovalRepository:
    def __init__(self, owner, *, scope, emit, ttl_seconds=1800):
        self.owner, self.ttl_seconds = dict(owner), ttl_seconds
        self.scope, self.emit = scope, emit

    def request(self, context, spec, call, key, signature):
        with session_factory()() as session:
            plan, task, _, _ = self.scope(session, self.owner, context)
            row = session.scalar(select(ToolApproval).where(ToolApproval.identity_key == key).with_for_update())
            if row:
                require(row.signature == signature and row.tool == spec.name,
                        "idempotency_conflict", "审批不能用于已改变的工具、参数或契约")
                if row.expires_at <= now() and row.status in {"pending", "approved"}:
                    row.status = "expired"
                if row.plan_version != plan.plan_version or (row.task_id and row.task_version != task.task_version):
                    row.status = "cancelled"
                if row.status in {"expired", "cancelled"}:
                    pending = session.get(PendingAction, row.id)
                    if pending and pending.status == "pending":
                        pending.status, pending.version = "cancelled", pending.version + 1
                session.commit()
                return ApprovalView(row.id, row.status)
            row = ToolApproval(id=new_uuid(), workspace_id=plan.workspace_id, user_id=UUID(context.run.user_id),
                plan_id=plan.id, task_id=task.id if "task_id" in self.owner else None,
                task_version=task.task_version if "task_id" in self.owner else None, plan_version=plan.plan_version,
                namespace=context.run.namespace, logical_id=call.logical_id, identity_key=key, signature=signature,
                tool=spec.name, arguments=call.arguments, status="pending", version=1,
                expires_at=now() + timedelta(seconds=self.ttl_seconds), created_at=now())
            session.add(row)
            session.add(PendingAction(id=row.id, plan_id=plan.id, user_id=row.user_id, kind="tool_approval",
                status="pending", version=1, detail={"tool": row.tool, "arguments": row.arguments,
                    "expires_at": row.expires_at.isoformat(), "available_actions": ["approve_tool", "reject_tool"],
                    "namespace": row.namespace}, created_at=now()))
            self.emit(session, plan.id, "tool.approval_requested", {"action_id": encode_id("pa", row.id), "tool": row.tool})
            session.commit()
            return ApprovalView(row.id, row.status)





from finance_multiagent.harness.ports.governance import ApprovalView
