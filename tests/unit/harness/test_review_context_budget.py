import asyncio

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.capabilities.context.middleware import ContextFragment, ContextMiddleware
from finance_multiagent.harness.core.contracts import ModelRequest


def test_optional_recall_cannot_overflow_current_conversation():
    from finance_multiagent.application.conversations.context import ConversationContextService
    async def model(request):
        return request
    current = [{"role": "user", "content": "核对当前收入，币种必须为人民币。"}]
    request = ModelRequest(messages=current, tools=[], fragments=(
        ContextFragment("memory", "memory", "背景" * 210000, required=False),))
    result = asyncio.run(ContextMiddleware(ConversationContextService("budget-test")).wrap_model_call(request, model))
    assert result.messages == current
    assert result.fragments == ()


def test_fragment_allocator_preserves_required_context_and_complete_pairs():
    from finance_multiagent.harness.capabilities.context.history import _size
    from finance_multiagent.harness.core.messages import from_wire
    from finance_multiagent.harness.core.messages import to_wire
    from finance_multiagent.harness.capabilities.context.history import model_history
    from finance_multiagent.harness.capabilities.context.service import allocate
    history = [{"role": "user", "content": "当前目标"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "name": "read", "arguments": {}}]},
               {"role": "tool", "tool_call_id": "c", "content": "收入 100 元"}]
    fragments = [ContextFragment("constraint", "contract", "币种必须为人民币"),
                 ContextFragment("large", "memory", "背景" * 1000, priority=10, required=False),
                 ContextFragment("small", "memory", "简洁作答", priority=5, required=False)]
    def compact(messages, limit):
        return [to_wire(m) for m in model_history([from_wire(m) for m in messages], budget=limit, shrink=True)]
    result = allocate(fragments, history, budget=200, cost=lambda m: _size(from_wire(m)), prepare_history=compact)
    assert result[-3:] == history
    assert any("币种必须为人民币" in m["content"] for m in result)
    assert any("简洁作答" in m["content"] for m in result)
    assert not any("背景" in m["content"] for m in result)
    with pytest.raises(DomainError) as exc:
        allocate(fragments, history, budget=1, cost=lambda m: _size(from_wire(m)), prepare_history=compact)
    assert exc.value.code == "context_overflow"


def test_optional_fragments_use_priority_and_exact_remaining_budget():
    from finance_multiagent.harness.capabilities.context.service import allocate
    fragments = [ContextFragment("low", "memory", "low", priority=1, required=False),
                 ContextFragment("high", "memory", "high", priority=10, required=False)]
    history = [{"role": "user", "content": "current"}]
    result = allocate(fragments, history, budget=2, cost=lambda m: 1,
                      prepare_history=lambda messages, limit: messages)
    assert len(result) == 2 and "high" in result[0]["content"]
    assert result[-1] == history[0]
