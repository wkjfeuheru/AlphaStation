import asyncio
import os
from sqlalchemy import select
import pytest

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


@pytest.mark.parametrize("status", ["ok", "error", "unknown_outcome"])
def test_new_tool_has_one_receipt_and_replays_only_known_outcome(factory, planned, status):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.application.research.invocations import ExistingInvocationService
    from finance_multiagent.harness.tools.gateway import ToolGateway
    from finance_multiagent.harness.tools.registry import ToolSpec
    from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    from finance_multiagent.harness.core.contracts import ToolCall
    from finance_multiagent.harness.core.contracts import ToolResult
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.shared.errors import DomainError
    with factory() as session:
        plan = root.locked(session, planned)
        owner = root.claim(session, planned)
        context = RuntimeContext(RunContext(str(plan.workspace_id), plan.root_spec["initiator_id"], str(owner["run_id"]),
            f"new-tool:{planned}", "main", allowed_tools={"fixture::operation"}))
        before = session.get(BudgetAccount, (planned, "tool_calls")).spent
        session.commit()
    effects = []
    def execute(args, context):
        effects.append("called")
        return ToolResult(status=status, error=None if status == "ok" else "reported_failure", content="known payload")
    spec = ToolSpec("fixture::operation", "custom tool", {"type": "object"}, execute)
    gateway = ToolGateway(permission=PermissionManager(), emit=lambda event: None, invocations=ExistingInvocationService())
    call = ToolCall(id="provider-id", name="fixture__operation", logical_id="host-call")
    marker = ROOT_OWNER.set(owner)
    try:
        assert asyncio.run(gateway.invoke(spec, call, context)).status == status
        if status == "unknown_outcome":
            with pytest.raises(DomainError) as unresolved:
                asyncio.run(gateway.invoke(spec, call, context))
            assert unresolved.value.code == "unknown_call"
        else:
            assert asyncio.run(gateway.invoke(spec, call, context)).status == status
    finally:
        ROOT_OWNER.reset(marker)
    assert effects == ["called"]
    with factory() as session:
        row, = session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == planned))
        assert row.tool == "fixture::operation" and row.status == {
            "ok": "succeeded", "error": "failed", "unknown_outcome": "unknown"}[status]
        assert session.get(BudgetAccount, (planned, "tool_calls")).spent == before + 1
