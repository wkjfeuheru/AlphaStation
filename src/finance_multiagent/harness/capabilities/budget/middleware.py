"""Expose live budget constraints; reservations remain owned by the shared ledger."""
import asyncio
from pydantic import BaseModel, Field

from ...core.middleware import BaseMiddleware
from ..context.middleware import ContextFragment


class BudgetState(BaseModel):
    remaining: dict[str, str] = Field(default_factory=dict)


class BudgetMiddleware(BaseMiddleware):
    name = "budget"
    state_schema = BudgetState

    def __init__(self, ledger, *, max_output_tokens=4096, request_output_tokens=None):
        if max_output_tokens < 1:
            raise ValueError("output token limit must be positive")
        if request_output_tokens is not None and not 1 <= request_output_tokens <= max_output_tokens:
            raise ValueError("requested output exceeds the configured limit")
        self.request_output_tokens = request_output_tokens
        self.ledger, self.max_output_tokens = ledger, max_output_tokens

    async def before_model(self, state, context):
        return {"remaining": await asyncio.to_thread(self.ledger.remaining)}

    async def wrap_model_call(self, request, handler):
        import json
        remaining = request.capability_state.get(self.name, {}).get("remaining", {})
        fragment = ContextFragment("budget.remaining", self.name,
            "当前可用预算（每次实际请求仍须预留）：" + json.dumps(remaining), priority=100)
        from ...core.contracts import ModelRequest
        target = request.max_output_tokens
        if self.request_output_tokens is not None and target == ModelRequest.max_output_tokens:
            target = self.request_output_tokens
        return await handler(request.override(max_output_tokens=min(target, self.max_output_tokens),
                                              fragments=(*request.fragments, fragment)))
