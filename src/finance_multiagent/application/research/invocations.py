"""Adapter to existing root, branch, workspace and admission receipt owners.

These resource services already perform the atomic lease/budget/receipt operations.
The gateway must not wrap them in a second accounting transaction. ContextVars are
propagated by to_thread; database sessions are created inside the resource service.
"""
import asyncio
from finance_multiagent.harness.core.contracts import ToolResult
from finance_multiagent.harness.runtime.tool_results import InvocationExecutor


class ExistingInvocationService(InvocationExecutor):
    async def execute(self, spec, call, context):
        from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
        from finance_multiagent.harness.runtime.ownership import TASK_OWNER
        if spec.receipt_policy == "gateway" and (TASK_OWNER.get() or ROOT_OWNER.get()):
            return await asyncio.to_thread(self._control, spec, call, context, TASK_OWNER.get() or ROOT_OWNER.get())
        return await self._execute(spec, call, context)

    def _control(self, spec, call, context, owner):
        from finance_multiagent.infrastructure.persistence.session import session_factory
        from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
        from finance_multiagent.application.research.ownership import owned_scope as scope
        from finance_multiagent.shared.serialization import digest
        from finance_multiagent.shared.errors import require
        from finance_multiagent.infrastructure.persistence.tool_receipts import begin
        from finance_multiagent.infrastructure.persistence.tool_receipts import finish
        logical = "control:" + digest([context.run.namespace, call.logical_id])[7:]
        with session_factory()() as session:
            plan, _, run, _ = scope(session, owner)
            record, fresh = begin(session, plan, run, logical, spec.name, call.arguments,
                retryable=lambda previous: previous.status == "succeeded" and
                    (previous.result or {}).get("status") == "waiting")
            if not fresh:
                require(record.status in {"succeeded", "failed"} and record.result is not None,
                        "unknown_call", "能力工具结果尚待核查")
                return ToolResult.model_validate(record.result)
            identity = record.id
            session.commit()
        from finance_multiagent.harness.runtime.ownership import INVOCATION
        marker = INVOCATION.set(identity)
        try:
            value = asyncio.run(self._execute(spec, call, context))
        finally:
            INVOCATION.reset(marker)
        with session_factory()() as session:
            scope(session, owner, settle=True)
            record = session.get(ToolInvocation, identity)
            status = "unknown" if value.status == "unknown_outcome" else "failed" if value.status == "error" else "succeeded"
            finish(session, record, status, error=value.error, result=value.model_dump(mode="json"))
            session.commit()
        return value

