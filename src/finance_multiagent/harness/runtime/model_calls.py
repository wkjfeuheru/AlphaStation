"""Meter each physical model attempt, including failed and auxiliary requests."""
import asyncio
from dataclasses import dataclass, replace
import inspect
from time import monotonic, time
from uuid import uuid4

from ..capabilities.retry_fallback.policy import RetryPolicy
from ..core.completion import validate_result
from ..ports.models import StructuredOutputError


@dataclass(frozen=True)
class ModelRoute:
    backend: object
    tier: str
    window: int


class ModelGateway:
    def __init__(self, backend, *, ledger, tier, window, authorize=None, retry=None, fallbacks=(),
                 repair_policy=None):
        self.backend, self.ledger, self.tier = backend, ledger, tier
        self.repair_policy = repair_policy
        self.window, self.authorize, self.retry = window, authorize, retry or RetryPolicy()
        self.routes = (ModelRoute(backend, tier, window), *fallbacks)
        if len(self.routes) > self.retry.max_attempts:
            raise ValueError("fallback routes exceed physical attempt limit")

    @staticmethod
    def _check(context):
        if context.cancelled():
            raise asyncio.CancelledError()
        if context.run.deadline is not None and time() >= context.run.deadline:
            raise TimeoutError("model deadline exceeded")

    async def _wait(self, awaitable, context):
        task = asyncio.ensure_future(awaitable)
        try:
            while not task.done():
                self._check(context)
                await asyncio.wait({task}, timeout=.1)
            self._check(context)
            return await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def complete(self, request, context):
        eligible = self.repair_policy is not None and self.repair_policy(request)
        repair_usage = None
        for attempt in range(1, self.retry.max_attempts + 1):
            self._check(context)
            # A format-only correction stays on the same authorized backend.
            if repair_usage is None:
                route = self.routes[min(attempt - 1, len(self.routes) - 1)]
            if self.authorize:
                decision = self.authorize(context, request, route.tier)
                allowed = await decision if inspect.isawaitable(decision) else decision
                if not allowed:
                    raise PermissionError("model access denied")
            # The backend measures the final wire payload, including output-schema
            # tools. Byte count is a conservative bound pending provider tokenizers.
            input_size = route.backend.request_size(request)
            if input_size + request.max_output_tokens > route.window:
                raise ValueError("context limit exceeded by final model request")
            attempt_id = uuid4()
            actual = request.override(attempt_id=str(attempt_id))
            await asyncio.to_thread(self.ledger.reserve, attempt_id, route.tier,
                                    input_size, actual.max_output_tokens)
            emitted = False

            async def event(value):
                nonlocal emitted
                if value.get("type") == "model.delta" and value.get("text"):
                    emitted = True
                    if eligible:
                        # The structured answer has not been validated. Never publish a rejected draft.
                        return
                if context.on_event:
                    returned = context.on_event(value)
                    if inspect.isawaitable(returned):
                        await returned

            started = monotonic()
            try:
                response = await self._wait(route.backend.complete(actual, replace(context, on_event=event)), context)
            except BaseException as error:
                usage = getattr(error, "usage", None)
                if usage is None:
                    await asyncio.to_thread(self.ledger.mark_unknown, attempt_id)
                else:
                    await asyncio.to_thread(self.ledger.settle, attempt_id, usage["input_tokens"],
                                           usage["output_tokens"], int((monotonic() - started) * 1000))
                if isinstance(error, asyncio.CancelledError):
                    raise
                if repair_usage is not None:
                    raise
                if (eligible and isinstance(error, StructuredOutputError)
                        and error.reason in {"missing", "invalid_json", "not_object", "schema", "mixed"}
                        and usage is not None and attempt < self.retry.max_attempts):
                    await event({"type": "model.format_repair_requested", "run_id": context.run.run_id,
                                 "attempt_id": str(attempt_id), "usage": usage, **error.diagnostics()})
                    repair_usage = usage
                    hint = "上次结构化提交未通过校验。仅用已有工具结果，按指定 Schema 单独提交完整结果。" \
                           "禁止再次执行程序、查询数据或编造缺失字段。"
                    if error.rule:
                        hint += " 请检查 JSON Schema 约束 " + error.rule + "。"
                    request = request.override(tools=[], system_prompt=request.system_prompt + "\n" + hint)
                    continue
                if not emitted and self.retry.retryable(error) and attempt < self.retry.max_attempts:
                    delay = self.retry.delay(attempt, error)
                    if context.run.deadline is None or time() + delay < context.run.deadline:
                        await self._wait(asyncio.sleep(delay), context)
                        continue
                raise
            if response.usage is None:
                await asyncio.to_thread(self.ledger.mark_unknown, attempt_id)
            else:
                await asyncio.to_thread(self.ledger.settle, attempt_id, response.usage["input_tokens"],
                                       response.usage["output_tokens"], int((monotonic() - started) * 1000))
            if repair_usage is not None:
                # A backend can ignore tool_choice. Never pass such calls to the dispatcher.
                try:
                    if response.tool_calls or response.finish_reason != "stop":
                        raise ValueError("invalid repair response")
                    validate_result(response.structured, request.response_schema)
                except (TypeError, ValueError):
                    raise StructuredOutputError("format repair rejected", reason="repair_rejected") from None
                if response.usage is not None:
                    response = response.model_copy(update={"usage": {
                        k: v + response.usage.get(k, 0) for k, v in repair_usage.items()
                    }})
            return response
        raise RuntimeError("invalid retry policy")
