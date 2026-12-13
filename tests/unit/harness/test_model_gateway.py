import asyncio
from importlib.util import find_spec

import pytest

from finance_multiagent.harness.core.contracts import ModelRequest
from finance_multiagent.harness.core.contracts import ModelResponse
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext


def gateway_type():
    assert find_spec("finance_multiagent.harness.runtime"), "model call governance is missing"
    from finance_multiagent.harness.runtime.model_calls import ModelGateway
    return ModelGateway


class Ledger:
    def __init__(self):
        self.holds, self.paid, self.unresolved = {}, {}, set()

    def reserve(self, call_id, tier, input_tokens, output_tokens):
        self.holds[call_id] = (input_tokens, output_tokens)

    def settle(self, call_id, input_tokens, output_tokens, elapsed):
        self.holds.pop(call_id)
        self.paid[call_id] = (input_tokens, output_tokens)

    def mark_unknown(self, call_id):
        self.unresolved.add(call_id)


class Backend:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def request_size(self, request):
        return 500 + sum(len(str(tool)) for tool in request.tools)

    async def complete(self, request, context):
        self.calls.append(request)
        if self.fail:
            raise TimeoutError("lost response")
        return ModelResponse(content="answer", usage={"input_tokens": 3, "output_tokens": 2})


def test_model_gateway_accounts_actual_usage_on_success():
    Gateway = gateway_type()
    backend, ledger = Backend(), Ledger()
    gateway = Gateway(backend, ledger=ledger, tier="standard", window=8000)
    result = asyncio.run(gateway.complete(ModelRequest(messages=[], tools=[], attempt_id="a"),
                         RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert result.content == "answer"
    assert list(ledger.paid.values()) == [(3, 2)]
    assert not ledger.holds


def test_final_tool_schema_is_included_in_window_check_before_sending():
    Gateway = gateway_type()
    backend, ledger = Backend(), Ledger()
    gateway = Gateway(backend, ledger=ledger, tier="standard", window=5000)
    request = ModelRequest(messages=[], tools=[{"description": "x" * 7000}])
    with pytest.raises(ValueError, match="context"):
        asyncio.run(gateway.complete(request, RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert not backend.calls and not ledger.holds


def test_lost_usage_keeps_each_attempt_reserved():
    Gateway = gateway_type()
    backend, ledger = Backend(fail=True), Ledger()
    gateway = Gateway(backend, ledger=ledger, tier="standard", window=8000)
    with pytest.raises(TimeoutError):
        asyncio.run(gateway.complete(ModelRequest(messages=[], tools=[], attempt_id="a"),
                    RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert len(backend.calls) == 3
    assert len(ledger.holds) == len(ledger.unresolved) == 3


def test_fallback_reauthorizes_and_accounts_each_physical_attempt():
    from finance_multiagent.harness.runtime.model_calls import ModelRoute
    from finance_multiagent.harness.capabilities.retry_fallback.policy import RetryPolicy
    primary, fallback, ledger, authorized = Backend(fail=True), Backend(), Ledger(), []
    gateway = gateway_type()(primary, ledger=ledger, tier="standard", window=8000,
        fallbacks=(ModelRoute(fallback, "fast", 8000),), retry=RetryPolicy(base_delay=0),
        authorize=lambda ctx, req, tier: authorized.append(tier) or True)
    asyncio.run(gateway.complete(ModelRequest(messages=[], tools=[]),
                RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert authorized == ["standard", "fast"]
    assert len(primary.calls) == len(fallback.calls) == 1
    assert len(ledger.unresolved) == len(ledger.paid) == 1
    assert primary.calls[0].attempt_id != fallback.calls[0].attempt_id


def test_streamed_text_prevents_retry_or_fallback():
    from finance_multiagent.harness.runtime.model_calls import ModelRoute
    class Interrupted(Backend):
        async def complete(self, request, context):
            await context.on_event({"type": "model.delta", "text": "visible"})
            raise TimeoutError("interrupted")
    fallback, ledger = Backend(), Ledger()
    gateway = gateway_type()(Interrupted(), ledger=ledger, tier="standard", window=8000,
                             fallbacks=(ModelRoute(fallback, "fast", 8000),))
    with pytest.raises(TimeoutError):
        asyncio.run(gateway.complete(ModelRequest(messages=[], tools=[]),
                    RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert not fallback.calls and len(ledger.unresolved) == 1


def test_protocol_error_with_usage_is_settled_without_retry():
    class ProtocolError(ValueError):
        usage = {"input_tokens": 17, "output_tokens": 9}
    class Invalid(Backend):
        async def complete(self, request, context):
            self.calls.append(request)
            raise ProtocolError("invalid structured output")
    backend, ledger = Invalid(), Ledger()
    gateway = gateway_type()(backend, ledger=ledger, tier="standard", window=8000)
    with pytest.raises(ProtocolError):
        asyncio.run(gateway.complete(ModelRequest(messages=[], tools=[]),
                    RuntimeContext(RunContext("w", "u", "r", "w:r", "main"))))
    assert list(ledger.paid.values()) == [(17, 9)] and not ledger.unresolved
    assert len(backend.calls) == 1


def test_cancellation_interrupts_transport_and_keeps_unknown_hold():
    from time import monotonic
    class Slow(Backend):
        closed = False
        async def complete(self, request, context):
            try:
                await asyncio.sleep(30)
            finally:
                self.closed = True
    backend, ledger, started = Slow(), Ledger(), monotonic()
    context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main"),
                             cancelled=lambda: monotonic() - started > .1)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(gateway_type()(backend, ledger=ledger, tier="standard", window=8000).complete(
            ModelRequest(messages=[], tools=[]), context))
    assert backend.closed and monotonic() - started < 2 and len(ledger.unresolved) == 1


def test_retry_after_accepts_http_date_and_permission_never_retries():
    from email.utils import formatdate
    from time import time
    from types import SimpleNamespace
    from finance_multiagent.harness.capabilities.retry_fallback.policy import RetryPolicy
    policy = RetryPolicy()
    error = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": formatdate(time() + 10, usegmt=True)}))
    assert 8 <= policy.delay(1, error) <= 10
    assert not policy.retryable(SimpleNamespace(code="PERMISSION_DENIED", retryable=True, status_code=503))


@pytest.mark.parametrize("case", [
    "budget", "cancel", "non_ptc", "tool_error", "unpaired", "incomplete", "no_usage", "unknown",
    "timeout", "bad_schema", "another_call", "second_error", "attempt_cap", "authorization",
])
def test_format_repair_is_bounded_and_fails_closed(case):
    from finance_multiagent.harness.capabilities.ptc.middleware import can_repair_result
    from finance_multiagent.harness.capabilities.retry_fallback.policy import RetryPolicy
    from finance_multiagent.harness.core.contracts import ToolCall
    from finance_multiagent.harness.ports.models import StructuredOutputError
    from finance_multiagent.shared.errors import DomainError

    class Failing(Backend):
        async def complete(self, request, context):
            self.calls.append(request)
            if len(self.calls) == 2:
                if case == "timeout":
                    raise TimeoutError()
                if case in {"another_call", "bad_schema"}:
                    return ModelResponse(tool_calls=[ToolCall(id="replay", name="execute_code", arguments={})]
                                         if case == "another_call" else [], structured={},
                                         usage={"input_tokens": 5, "output_tokens": 1})
            exc = StructuredOutputError("schema", reason="invalid" if case == "unknown" else "schema")
            if case != "no_usage":
                exc.usage = {"input_tokens": 2, "output_tokens": 1}
            raise exc

    class Limited(Ledger):
        def reserve(self, *args):
            if case == "budget" and self.paid:
                raise DomainError("quota_exceeded", "limit")
            super().reserve(*args)

    backend, ledger = Failing(), Limited()
    gateway = gateway_type()(backend, ledger=ledger, tier="standard", window=64000,
                             authorize=lambda *_: case != "authorization" or not ledger.paid,
                             retry=RetryPolicy(max_attempts=1 if case == "attempt_cap" else 3),
                             repair_policy=can_repair_result)
    content = {"tool_error": '{"status":"error","summary":"failed"}',
               "incomplete": '{"summary":"partial","missing":["price"]}'}.get(case, '{"summary":"done"}')
    request = ModelRequest(messages=[
        {"role": "assistant", "tool_calls": [{"id": "p", "name": "read" if case == "non_ptc" else "execute_code"}]},
        {"role": "tool", "tool_call_id": "other" if case == "unpaired" else "p", "content": content}],
        tools=[], response_schema={"type": "object", "required": ["ok"]})
    context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main"),
                             cancelled=lambda: case == "cancel" and bool(ledger.paid))
    error = {"budget": DomainError, "cancel": asyncio.CancelledError, "timeout": TimeoutError,
             "authorization": PermissionError}.get(case, StructuredOutputError)
    with pytest.raises(error):
        asyncio.run(gateway.complete(request, context))
    assert len(backend.calls) == (2 if case in {"timeout", "bad_schema", "another_call", "second_error"} else 1)
    assert len(ledger.paid) + len(ledger.unresolved) == len(backend.calls)
    assert len(ledger.unresolved) == int(case in {"timeout", "no_usage"})
