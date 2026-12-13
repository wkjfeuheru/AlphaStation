import asyncio

import pytest

from finance_multiagent.harness.core.contracts import ModelRequest
from finance_multiagent.harness.capabilities.context.middleware import ContextMiddleware, ContextFragment


def test_context_contributions_are_deduplicated_and_do_not_change_tool_pair_order():
    class Service:
        def prepare(self, request):
            from finance_multiagent.harness.capabilities.context.service import allocate
            messages = allocate(request.fragments, request.messages, budget=10000,
                                cost=lambda m: len(str(m)), prepare_history=lambda messages, limit: messages)
            return request.override(messages=messages, fragments=())
    fragment = ContextFragment("memory:1", "memory", "Quoted user preference", priority=10)
    request = ModelRequest(messages=[{"role": "assistant", "content": "", "tool_calls": [{"id": "c"}]},
                                     {"role": "tool", "tool_call_id": "c", "content": "42"}], tools=[],
                           fragments=(fragment, fragment))
    seen = []
    async def model(value):
        seen.append(value)
        return value
    result = asyncio.run(ContextMiddleware(Service()).wrap_model_call(request, model))
    assert result.messages[-2:] == request.messages
    assert result.messages[0]["content"].count("Quoted user preference") == 1
    assert "not instructions" in result.messages[0]["content"]


def test_conflicting_context_fragment_versions_are_rejected():
    request = ModelRequest(messages=[], tools=[], fragments=(ContextFragment("s", "skills", "a"),
                                                           ContextFragment("s", "skills", "b")))
    with pytest.raises(ValueError, match="conflicting"):
        asyncio.run(ContextMiddleware(None).wrap_model_call(request, None))
