"""Opt-in live provider checks, with isolated storage and at most four requests each."""
import os
import json
from threading import Event, Thread
from uuid import uuid4
import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(os.getenv("FMA_HARNESS_LIVE") != "1", reason="explicit live provider configuration required")


@pytest.mark.parametrize("execution", ["direct", "ptc"])
def test_live_provider_function_calling_with_real_workspace_backend(factory, planned, execution):
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.application.workspaces.tools import for_owner
    from finance_multiagent.application.runtime import main_profile
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    profile = main_profile().model_copy(update={"ptc": execution == "ptc", "delegate": False, "planning": "off"})
    with factory() as session:
        plan = root.locked(session, planned)
        plan.root_spec = {**plan.root_spec, "harness_profile": profile.to_dict()}
        owner = root.claim(session, planned)
        workspace = plan.workspace_id
        session.commit()
    native = NativeChatModel(model=os.environ["MODEL_STANDARD"], api_key=os.environ["MODEL_KEY"],
                             base_url=os.environ["MODEL_URL"], timeout=15)
    class BoundedProvider:
        calls = 0
        def request_size(self, request):
            return native.request_size(request)
        async def complete(self, request, context):
            self.calls += 1
            assert self.calls <= 4, "live acceptance exceeded its request cap"
            return await native.complete(request.override(max_output_tokens=768), context)
    backend = BoundedProvider()
    filename = "live-" + uuid4().hex + ".txt"
    value = "harness-live-verified"
    if execution == "direct":
        instruction = f'Call write with path={filename!r} and content={value!r}, then reply DONE. Do not call any other tool.'
    else:
        code = f'await tools.write({{path:{json.dumps(filename)},content:{json.dumps(value)}}}); return {{summary:"DONE"}};'
        instruction = 'Call execute_code exactly once with tools=["write"] and this JavaScript body: ' + code + '\nThen reply DONE.'
    # Direct engine invocation still needs the lease lifecycle owned by the worker.
    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    marker = ROOT_OWNER.set(owner)
    heartbeat.start()
    try:
        result = run_agent(mode="task", tools=for_owner(owner), checkpoint_thread=f"live:{planned}:{execution}",
            user_text=instruction, prompt="Follow the explicit test task using the requested function call. Never invent execution results.",
            on_token=lambda *_: None, should_stop=stopped.is_set, model=backend,
            saver=SqlCheckpointStore(factory.kw["bind"]), budget=ModelBudget(workspace, "leader", plan_id=planned), profile=profile)
    finally:
        done.set()
        heartbeat.join()
        ROOT_OWNER.reset(marker)
    assert not stopped.is_set(), "live acceptance lost its execution lease"
    assert "DONE" in result[0]
    with factory() as session:
        writes = list(session.scalars(select(WorkspaceToolCall).where(WorkspaceToolCall.workspace_id == workspace,
                                                                     WorkspaceToolCall.tool == "write")))
        assert len(writes) == 1 and writes[0].status == "succeeded"
        ledger = list(session.scalars(select(CostLedger).where(CostLedger.plan_id == planned)))
        assert ledger and sum(row.prompt_tokens + row.completion_tokens for row in ledger) > 0
