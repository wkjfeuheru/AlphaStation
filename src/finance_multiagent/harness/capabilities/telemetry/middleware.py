import inspect
from time import monotonic

from ...core.middleware import BaseMiddleware
from ...ports.models import StructuredOutputError


class TelemetryMiddleware(BaseMiddleware):
    name = "telemetry"

    def __init__(self, emit, *, run_id):
        self.sink, self.run_id = emit, run_id

    async def emit(self, event, **fields):
        result = self.sink({"type": event, "run_id": self.run_id, **fields})
        if inspect.isawaitable(result):
            await result

    async def before_agent(self, state, context):
        await self.emit("agent.started", namespace=context.run.namespace, revision=state["revision"])

    async def after_agent(self, state, context):
        await self.emit("agent.finished", status=state["status"], usage=state["usage"])

    async def wrap_model_call(self, request, next_handler):
        start = monotonic()
        await self.emit("model.call_started", attempt_id=request.attempt_id)
        try:
            result = await next_handler(request)
        except BaseException as error:
            from finance_multiagent.shared.errors import DomainError
            fields = {"error_code": error.code} if isinstance(error, DomainError) else {}
            if isinstance(error, StructuredOutputError):
                fields = error.diagnostics()
            await self.emit("model.call_failed", attempt_id=request.attempt_id, exception_type=type(error).__name__, **fields)
            raise
        await self.emit("model.call_finished", attempt_id=request.attempt_id, usage=result.usage,
                        duration_ms=int((monotonic() - start) * 1000), finish_reason=result.finish_reason)
        return result
