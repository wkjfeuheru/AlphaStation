"""Budget prompt projection uses the same live ledger as request reservations."""
import asyncio
from finance_multiagent.harness.capabilities.budget.middleware import BudgetMiddleware
from finance_multiagent.harness.core.contracts import ModelRequest


def test_budget_context_uses_live_ledger_without_reserving_twice():
    class Ledger:
        reads = 0
        def remaining(self):
            self.reads += 1
            return {"tokens": "50"}
    ledger = Ledger()
    middleware = BudgetMiddleware(ledger, max_output_tokens=32)
    async def run():
        state = await middleware.before_model({}, None)
        async def send(request):
            assert request.max_output_tokens == 32
            assert '"50"' in request.fragments[0].content
            return "sent"
        return await middleware.wrap_model_call(ModelRequest(messages=[], tools=[], capability_state={"budget": state}), send)
    assert asyncio.run(run()) == "sent" and ledger.reads == 1
