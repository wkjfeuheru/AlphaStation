from pydantic import BaseModel
from ...core.middleware import BaseMiddleware


class ApprovalState(BaseModel):
    pending: str | None = None


class HITLMiddleware(BaseMiddleware):
    name = "hitl"
    state_schema = ApprovalState

    async def wrap_tool_call(self, request, next_handler):
        result = await next_handler(request)
        pending = result.wait_ref if (result.wait_ref or "").startswith("tool-approval:") else None
        return result.model_copy(update={"state_delta": {**result.state_delta, self.name: {"pending": pending}}})
