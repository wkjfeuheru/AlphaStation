"""Direct quality repair stays within the model window and the existing ledger."""
import asyncio
from types import SimpleNamespace

import pytest

from finance_multiagent.application.delivery.results import review
from finance_multiagent.application.research import context, execution
from finance_multiagent.harness.capabilities.budget.middleware import BudgetMiddleware
from finance_multiagent.harness.core.contracts import ModelRequest


@pytest.mark.parametrize("status", [None, "pending", "repairing"])
def test_date_binding_and_repair_are_scoped_to_direct_root(monkeypatch, status):
    plan = SimpleNamespace(id=1, evaluator_task_id=None, orchestration={"delivery": {"purpose": "answer"}})
    task = SimpleNamespace(id=1, outputs_spec={"summary": "summary"})
    feedback = {"status": status} if status else None
    monkeypatch.setattr(review, "proposal_feedback", lambda *_: feedback)
    parts = []
    _, _, structured, repairing = execution.output_contract(None, plan, task, None, False, parts)
    assert structured and repairing == (status == "repairing")
    prompt = "".join(parts)
    assert "data_cutoff" in prompt and "period" in prompt and "抓取日" in prompt
    assert ("本轮修复" in prompt) == repairing
    task.id = 2
    parts = []
    assert execution.output_contract(None, plan, task, None, False, parts)[2:] == (False, False)
    assert not parts


def test_repair_reserve_respects_window_and_explicit_request():
    assert context.repair_limit(65536, 4096) == 8192
    assert context.repair_limit(8192, 4096) == 4096
    assert context.repair_limit(200000, 4096) == 8192

    async def receive(request):
        return request.max_output_tokens

    request = ModelRequest(messages=[], tools=[])
    base = BudgetMiddleware(None)
    repair = BudgetMiddleware(None, max_output_tokens=8192, request_output_tokens=8192)
    assert asyncio.run(base.wrap_model_call(request, receive)) == 4096
    assert asyncio.run(repair.wrap_model_call(request, receive)) == 8192
    assert asyncio.run(repair.wrap_model_call(request.override(max_output_tokens=1024), receive)) == 1024
    with pytest.raises(ValueError):
        BudgetMiddleware(None, max_output_tokens=4096, request_output_tokens=8192)
