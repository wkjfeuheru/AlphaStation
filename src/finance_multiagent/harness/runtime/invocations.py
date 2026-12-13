"""Host-assigned invocation identity, propagated into resource adapters."""
from contextvars import ContextVar
from finance_multiagent.harness.core.middleware import BaseMiddleware

tool_call_id: ContextVar[str | None] = ContextVar("tool_call_id", default=None)
receipt_observation: ContextVar[dict | None] = ContextVar('receipt_observation',default=None)


def observe_receipt(identity=None, *, reused):
    observation=receipt_observation.get()
    if observation is not None:
        observation.update(reused=reused,receipt_id=str(identity) if identity else None)


call_deadline: ContextVar[float | None] = ContextVar("call_deadline", default=None)


class InvocationIdentity(BaseMiddleware):
    name = "invocation_identity"

    async def wrap_tool_call(self, request, next_handler):
        marker = tool_call_id.set(request.logical_id)
        try:
            return await next_handler(request)
        finally:
            tool_call_id.reset(marker)
