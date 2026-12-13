"""Exercise a real JS sandbox and durable receipts with an offline model transcript."""
import json
import os
from threading import Event, Thread

import pytest
from sqlalchemy import select

from finance_multiagent.application.operations.model_budget import ModelBudget
from finance_multiagent.application.research.root_worker import _heartbeat
from finance_multiagent.application.runtime import run_agent
from finance_multiagent.application.workspaces.tools import for_owner
from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall
from finance_multiagent.harness.ports.models import StructuredOutputError
from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from support.profit_chain import claim

pytestmark = pytest.mark.skipif(os.getenv("FMA_S4_TEST") != "1", reason="isolated SQL and sandbox required")


def test_failed_final_uses_tool_history_and_does_not_rerun_program(factory, planned, monkeypatch):
    from finance_multiagent.application.operations import model_budget
    monkeypatch.setattr(model_budget, "require_tier", lambda _: {"model_name": "fixture", "price_per_mtok": "1"})
    owner, profile, workspace = claim(factory, planned)
    attempts = []

    class Provider:
        def request_size(self, request):
            return len(json.dumps(request.messages).encode())

        async def complete(self, request, context):
            attempts.append(request.attempt_id)
            usage = {"input_tokens": 42, "output_tokens": 7}
            if len(attempts) == 1:
                call = ToolCall(id="calc", name="execute_code", arguments={
                    "tools": ["read"], "code": "return {summary: String(17 * 3), missing: []};"})
                return ModelResponse(tool_calls=[call], usage=usage)
            assert request.messages[-1]["tool_call_id"] == "calc"
            answer = json.loads(request.messages[-1]["content"])
            assert answer["summary"] == "51"
            if len(attempts) == 2:
                error = StructuredOutputError("private draft", reason="schema", rule="required")
                error.usage = usage
                raise error
            assert len(attempts) == 3 and not request.tools
            assert "private draft" not in request.system_prompt
            result = {"value": int(answer["summary"])}
            return ModelResponse(content=json.dumps(result), structured=result, usage=usage)

    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    token = ROOT_OWNER.set(owner)
    heartbeat.start()
    try:
        answer, usage, _ = run_agent(mode="task", tools=for_owner(owner), checkpoint_thread=f"repair:{planned}",
            user_text="计算乘积", prompt="使用程序计算。", on_token=lambda *_: None,
            should_stop=stopped.is_set, model=Provider(), saver=SqlCheckpointStore(factory.kw["bind"]),
            budget=ModelBudget(workspace, "leader", plan_id=planned), profile=profile,
            output_schema={"type": "object", "required": ["value"], "properties": {"value": {"type": "integer"}}})
    finally:
        done.set()
        heartbeat.join()
        ROOT_OWNER.reset(token)
    assert not stopped.is_set() and len(set(attempts)) == 3
    assert json.loads(answer) == {"value": 51}
    assert usage == {"prompt_tokens": 126, "completion_tokens": 21}
    with factory() as session:
        receipt, = session.scalars(select(ToolInvocation).where(
            ToolInvocation.plan_id == planned, ToolInvocation.tool == "execute_code"))
        sandbox, = session.scalars(select(SandboxExecution).where(SandboxExecution.plan_id == planned))
        assert receipt.status == sandbox.status == "succeeded"
        payments = session.scalars(select(CostLedger).where(CostLedger.plan_id == planned))
        assert {str(row.id) for row in payments} == set(attempts)
        event, = session.scalars(select(PlanEvent).where(
            PlanEvent.plan_id == planned, PlanEvent.type == "harness.model.format_repair_requested"))
        assert event.payload["error_code"] == "structured_output_schema"
        assert event.payload["schema_rule"] == "required"
        assert "private draft" not in str(event.payload)
