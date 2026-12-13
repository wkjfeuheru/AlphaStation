"""Authorization, durable identity and actual-attempt accounting for every tool."""
import asyncio
import hashlib
import inspect
import json
from time import time

from jsonschema import Draft202012Validator

from finance_multiagent.harness.core.contracts import ToolResult
from ..capabilities.retry_fallback.policy import RetryPolicy
from ..runtime.tool_results import invoke_handler


class ToolGateway:
    def __init__(self, *, permission, emit, budget=None, journal=None, retry=None, approvals=None, invocations=None, transcript=None):
        if invocations is None and (budget is None or journal is None):
            raise ValueError("an invocation service or budget and journal are required")
        if invocations is not None and (budget is not None or journal is not None):
            raise ValueError("a call must have exactly one accounting and receipt owner")
        self.permission, self.budget, self.journal, self.emit = permission, budget, journal, emit
        self.retry, self.approvals = retry or RetryPolicy(), approvals
        self.invocations = invocations
        self.transcript = transcript

    async def _event(self, context, call, kind, **fields):
        value = self.emit({"type": kind, "run_id": context.run.run_id, "call_id": call.logical_id,
                           "tool": call.name, **fields})
        if inspect.isawaitable(value):
            await value

    async def _authorize(self, spec, call, context):
        if context.cancelled():
            raise asyncio.CancelledError()
        if context.run.deadline is not None and time() >= context.run.deadline:
            return ToolResult(status="error", error="TIMEOUT")
        decision = await self.permission.decide(context, spec, call.arguments)
        if decision == "deny":
            return ToolResult(status="error", error="PERMISSION_DENIED")
        if decision == "ask":
            if self.approvals is None:
                return ToolResult(status="error", error="APPROVAL_REQUIRED")
            return await self.approvals.authorize(context, spec, call)
        return None

    async def invoke(self, spec, call, context):
        if self.transcript is None:
            return await self._invoke(spec, call, context)
        async def record(kind, **payload):
            value = self.transcript({'type':kind, 'run_id':context.run.run_id, 'call_id':call.logical_id,
                'tool':spec.name, '_log':{'caller_mode':context.run.caller_mode,
                                        'parent_run_id':context.run.parent_run_id, **payload}})
            if inspect.isawaitable(value):
                await value
        await record('transcript.tool_call', arguments=call.arguments)
        from ..runtime.invocations import receipt_observation
        observation={}
        marker=receipt_observation.set(observation)
        try:
            result = await self._invoke(spec, call, context)
        except BaseException as error:
            await record('transcript.tool_result', result={'status':'unknown_outcome',
                         'error':getattr(error,'code',type(error).__name__)}, **observation)
            raise
        finally:
            receipt_observation.reset(marker)
        await record('transcript.tool_result', result=result.model_dump(mode='json'), **observation)
        return result

    async def _invoke(self, spec, call, context):
        await self._event(context, call, "tool.started")
        if not call.logical_id:
            raise ValueError("host-assigned logical call identity is required")
        if list(Draft202012Validator(spec.schema).iter_errors(call.arguments)):
            return ToolResult(status="error", error="INVALID_ARGUMENT")
        refused = await self._authorize(spec, call, context)
        if refused:
            await self._event(context, call, "tool.refused", status=refused.status, code=refused.error)
            return refused
        if self.invocations is not None:
            from ..capabilities.permission.current import authorized_call
            from ..runtime.invocations import call_deadline
            limit = call_deadline.set(context.run.deadline)
            marker = authorized_call.set((spec.name, call.logical_id))
            try:
                result = await self.invocations.execute(spec, call, context)
            finally:
                call_deadline.reset(limit)
                authorized_call.reset(marker)
            await self._event(context, call, "tool.finished", status=result.status)
            return result
        key = json.dumps([context.run.workspace_id, context.run.user_id, context.run.run_id, call.logical_id])
        signature = hashlib.sha256(json.dumps([spec.fingerprint, call.arguments], sort_keys=True,
                                             allow_nan=False).encode()).hexdigest()
        prior = await self.journal.begin(key, signature)
        if prior is not None:
            from ..runtime.invocations import observe_receipt
            observe_receipt(reused=True)
            return ToolResult.model_validate(prior)
        for attempt in range(1, self.retry.max_attempts + 1):
            refused = await self._authorize(spec, call, context)
            if refused:
                await self.journal.finish(key, refused.model_dump(mode="json"))
                return refused
            identity = f"{call.logical_id}:attempt:{attempt}"
            await self.budget.reserve(context, identity, {"tool_calls": 1})
            await self._event(context, call, "tool.attempt", attempt_id=identity)
            try:
                value = await invoke_handler(spec, call, context)
                result = value if isinstance(value, ToolResult) else ToolResult(content=value)
                if result.status == "waiting":
                    raise ValueError("waiting must be decided before tool execution")
            except asyncio.CancelledError:
                await self.budget.unknown(context, identity)
                result = ToolResult(status="unknown_outcome", error="UNKNOWN_OUTCOME")
                await self.journal.finish(key, result.model_dump(mode="json"))
                raise
            except Exception as error:
                await self.budget.unknown(context, identity)
                safe_retry = spec.read_only or spec.idempotent
                transient = self.retry.retryable(error)
                if transient and safe_retry and attempt < self.retry.max_attempts:
                    delay = self.retry.delay(attempt, error)
                    if context.run.deadline is None or time() + delay < context.run.deadline:
                        await asyncio.sleep(delay)
                        continue
                result = ToolResult(status="unknown_outcome" if not spec.read_only else "error",
                                    error="UNKNOWN_OUTCOME" if not spec.read_only else "TOOL_UNAVAILABLE")
                await self.journal.finish(key, result.model_dump(mode="json"))
                await self._event(context, call, "tool.failed", code=result.error, exception_type=type(error).__name__)
                if not transient and not getattr(error, "code", None):
                    raise
                return result
            await self.budget.settle(context, identity, {"tool_calls": 1})
            await self.journal.finish(key, result.model_dump(mode="json"))
            await self._event(context, call, "tool.finished", status=result.status)
            return result
        raise RuntimeError("invalid retry policy")
