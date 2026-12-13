"""Scoped workspace service reusing lease fencing, file journals and SandboxManager."""
import json
from dataclasses import dataclass, replace
from typing import Callable
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.tools.workspace import SPECS

@dataclass
class CoreContext:
    workspace_id: object
    scope: str
    guard: Callable
    stop: Callable = lambda: False
    owner: dict | None = None


class WorkspaceToolService:
    def __init__(self, context):
        self.context = context

    def execute(self, name, raw):
        from finance_multiagent.application.workspaces.tool_execution import execute
        context = self.context
        def guard(session):
            execution = context.guard(session)
            if context.owner:
                from finance_multiagent.application.research.agent_tools import permitted
                from finance_multiagent.application.research.agent_tools import task_scope
                from finance_multiagent.application.research.agent_tools import live_tools
                plan, task, run = execution
                from finance_multiagent.harness.capabilities.permission.resources import require_approval_gate
                require_approval_gate(plan.root_spec["tool_grant"].get("ask", []), name)
                if not permitted(plan, name):
                    raise DomainError("permission_denied", "核心工具已撤权")
                if "task_id" in context.owner and task.kind == "agent":
                    plan, _, _, instance, _, _ = task_scope(session, context.owner)
                    if name not in live_tools(session, plan, instance):
                        raise DomainError("permission_denied", "核心工具不在子任务当前授权中")
            return execution
        bound = replace(context, guard=guard)
        from pydantic import ValidationError
        try:
            args = SPECS[name][1].model_validate(raw).model_dump(mode="json")
            return json.dumps(execute(bound, name, args), ensure_ascii=False, default=str)
        except (DomainError, ValidationError) as exc:
            if getattr(exc, "code", None) == "workspace_recovery_required":
                raise
            return json.dumps({"error": getattr(exc, "code", "contract_violation"),
                               "message": getattr(exc, "message", "工具参数不符合约定")}, ensure_ascii=False)

def for_owner(owner, *, stop=lambda: False):
    def guard(session):
        if "task_id" in owner:
            from finance_multiagent.application.research.branches import guard as check
            plan, task, run = check(session, owner)
            if plan.pause_requested:
                raise DomainError("cancelled", "Research is paused")
            if owner.get("sandbox_id"):
                from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
                from finance_multiagent.shared.clock import now
                stage = session.get(SandboxExecution, owner["sandbox_id"], populate_existing=True)
                if not stage or stage.status != "running" or not stage.deadline or stage.deadline <= now():
                    raise DomainError("stale_execution", "PTC 阶段已结束或超时")
            if task.kind == "agent":
                from finance_multiagent.application.research.agent_tools import task_scope
                task_scope(session, owner)
            return plan, task, run
        from finance_multiagent.application.research.root_state import guard as check
        from finance_multiagent.application.research.root_worker import spec
        plan, run = check(session, owner)
        if plan.pause_requested:
            raise DomainError("cancelled", "Research is paused")
        if owner.get("sandbox_id"):
            from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
            from finance_multiagent.shared.clock import now
            stage = session.get(SandboxExecution, owner["sandbox_id"], populate_existing=True)
            if not stage or stage.plan_id != plan.id or stage.plan_run_id != run.id or stage.status != "running" or stage.deadline <= now():
                raise DomainError("stale_execution", "PTC 阶段已结束或超时")
        return plan, spec(plan), run
    from finance_multiagent.infrastructure.persistence.session import session_factory
    with session_factory()() as session:
        plan, task, run = guard(session)
        scope = (f"task:{task.id}:v{owner['task_version']}" if "task_id" in owner
                 else f"plan:{plan.id}:v{owner['plan_version']}")
        workspace_id = plan.workspace_id
    context = CoreContext(workspace_id, scope, guard, stop, owner)
    from finance_multiagent.application.workspaces.tool_execution import recover_workspace
    recover_workspace(context)
    return WorkspaceToolService(context)


def for_turn(turn, token, *, stop):
    from finance_multiagent.application.conversations.queue import guard_write
    def guard(session):
        guard_write(session, turn, token)
        return None
    context = CoreContext(turn.workspace_id, f"turn:{turn.id}", guard, stop)
    from finance_multiagent.application.workspaces.tool_execution import recover_workspace
    recover_workspace(context)
    return WorkspaceToolService(context)
