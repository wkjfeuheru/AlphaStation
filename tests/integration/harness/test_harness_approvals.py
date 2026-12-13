import asyncio
import os
from uuid import UUID
import pytest
from sqlalchemy import select, func

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


def test_approval_wait_releases_lease_and_new_worker_executes_once(factory, planned):
    from support.native_fixtures import ScriptedModel
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.application.workspaces.tools import for_owner
    from finance_multiagent.application.runtime import main_profile
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research.orchestration import park
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.application.operations.tool_approvals import decide
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    store = SqlCheckpointStore(factory.kw["bind"])
    with factory() as session:
        plan = root.locked(session, planned)
        plan.root_spec = {**plan.root_spec, "tool_grant": {**plan.root_spec["tool_grant"], "ask": ["write"]}}
        owner = root.claim(session, planned)
        workspace, actor = plan.workspace_id, UUID(plan.root_spec["initiator_id"])
        session.commit()
    namespace = f"approval-integration:{planned}"
    def execute(identity, responses):
        marker = ROOT_OWNER.set(identity)
        try:
            return run_agent(mode="task", tools=for_owner(identity), checkpoint_thread=namespace,
                user_text="将 42 写入 approval.txt", on_token=lambda *_: None, should_stop=lambda: False,
                model=ScriptedModel(responses=responses), saver=store, budget=ModelBudget(workspace, "leader", plan_id=planned),
                profile=main_profile(), resume_checkpoint=True)
        finally:
            ROOT_OWNER.reset(marker)
    response = ModelResponse(tool_calls=[{"id": "write", "name": "write", "arguments": {"path": "approval.txt", "content": "42"}}],
                             usage={"input_tokens": 10, "output_tokens": 4})
    with pytest.raises(DomainError) as waiting:
        execute(owner, [response])
    assert waiting.value.code == "agent_waiting", repr(waiting.value.__cause__)
    with factory() as session:
        approval = session.scalar(select(ToolApproval).where(ToolApproval.plan_id == planned))
        assert approval.status == "pending"
        assert session.scalar(select(func.count()).select_from(ToolInvocation).where(ToolInvocation.plan_id == planned)) == 0
        assert session.scalar(select(func.count()).select_from(WorkspaceToolCall).where(WorkspaceToolCall.workspace_id == workspace)) == 0
        park(session, owner, reason="tool_approval", checkpoint=waiting.value.details["checkpoint"])
        plan = root.locked(session, planned)
        plan.orchestration = {**plan.orchestration, "wait": {**plan.orchestration["wait"], "approval_id": str(approval.id)}}
        session.commit()
        assert session.get(PlanRun, owner["run_id"]).lease_expires_at is None
        decide(session, approval.id, session.get(User, actor), approved=True, expected_version=1)
        session.commit()
        replacement = root.claim(session, planned)
        assert replacement and replacement["lease_token"] != owner["lease_token"]
        session.commit()
    final = ModelResponse(content="已写入", usage={"input_tokens": 20, "output_tokens": 3})
    assert execute(replacement, [final])[0] == "已写入"
    # Terminal checkpoint replay must not issue another model or physical write.
    assert execute(replacement, [])[0] == "已写入"
    with factory() as session:
        calls = list(session.scalars(select(WorkspaceToolCall).where(WorkspaceToolCall.workspace_id == workspace)))
        assert len(calls) == 1 and calls[0].status == "succeeded"


def test_concurrent_approval_requests_share_identity_and_bind_arguments(factory, planned):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    from finance_multiagent.harness.core.contracts import ToolCall
    from finance_multiagent.harness.tools.registry import ToolSpec
    from finance_multiagent.application.operations.tool_approvals import decide
    from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.clock import now
    from datetime import timedelta
    with factory() as session:
        plan = root.locked(session, planned)
        owner = root.claim(session, planned)
        context = RuntimeContext(RunContext(str(plan.workspace_id), plan.root_spec["initiator_id"], str(owner["run_id"]),
                                            f"concurrent:{planned}", "main", allowed_tools={"write"}))
        session.commit()
    from finance_multiagent.composition.agents import approvals
    service = approvals(owner)
    tool = ToolSpec("write", "write", {"type": "object"}, None, risk="high")
    call = ToolCall(id="c", name="write", arguments={"path": "approved.txt"}, logical_id="call")
    def request():
        return asyncio.run(service.authorize(context, tool, call))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: request(), range(4)))
    assert len({item.wait_ref for item in results}) == 1
    with pytest.raises(DomainError) as changed:
        asyncio.run(service.authorize(context, tool, call.model_copy(update={"arguments": {"path": "other.txt"}})))
    assert changed.value.code == "idempotency_conflict"
    with pytest.raises(DomainError):
        asyncio.run(service.authorize(replace(context, run=replace(context.run, user_id=str(__import__('uuid').uuid4()))), tool, call))
    with factory() as session:
        row, = session.scalars(select(ToolApproval).where(ToolApproval.plan_id == planned))
        actor = session.get(User, UUID(context.run.user_id))
        decide(session, row.id, actor, approved=False, expected_version=1)
        session.commit()
        decide(session, row.id, actor, approved=False, expected_version=1)
        with pytest.raises(DomainError):
            decide(session, row.id, actor, approved=True, expected_version=1)
    assert request().error == "APPROVAL_REJECTED"
    another = call.model_copy(update={"logical_id": "expiring"})
    asyncio.run(service.authorize(context, tool, another))
    with factory() as session:
        row = session.scalar(select(ToolApproval).where(ToolApproval.plan_id == planned, ToolApproval.status == "pending"))
        row.expires_at = now() - timedelta(seconds=1)
        session.commit()
        with pytest.raises(DomainError) as expired:
            decide(session, row.id, actor, approved=True, expected_version=1)
        assert expired.value.code == "approval_expired"
    assert asyncio.run(service.authorize(context, tool, another)).error == "APPROVAL_EXPIRED"
