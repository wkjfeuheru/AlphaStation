import asyncio

import pytest

from finance_multiagent.harness.core.contracts import ModelRequest, ModelResponse, ToolCall
from finance_multiagent.shared.errors import DomainError


def test_research_context_cannot_expand_budget_output_limit():
    from finance_multiagent.application.research.context import middleware
    from finance_multiagent.harness.capabilities.budget.middleware import BudgetMiddleware
    from finance_multiagent.harness.core.middleware import compose
    async def terminal(request):
        return request
    request = ModelRequest(messages=[{'role': 'user', 'content': '继续'}], tools=[])
    result = asyncio.run(compose([BudgetMiddleware(None, max_output_tokens=512), middleware()],
                                'wrap_model_call', terminal)(request))
    assert result.max_output_tokens == 512


@pytest.mark.parametrize('response', [
    ModelResponse(content='a free form answer'),
    ModelResponse(content='{"summary":"ok","missing":["' + 'x' * 257 + '"]}'),
])
def test_child_final_response_requires_bounded_schema(response):
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentOutputMiddleware
    from finance_multiagent.harness.capabilities.subagent.results import Summary, ResultLimits
    async def terminal(request):
        return response
    request = ModelRequest(messages=[], tools=[], response_schema=Summary.model_json_schema())
    with pytest.raises(DomainError) as error:
        asyncio.run(SubagentOutputMiddleware(ResultLimits()).wrap_model_call(request, terminal))
    assert error.value.code == 'subagent_result_invalid'


def test_output_limits_do_not_apply_to_ptc_source_or_tool_arguments():
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentOutputMiddleware
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, Summary
    response = ModelResponse(tool_calls=[ToolCall(id='code', name='execute_code', arguments={'code': 'x' * 15000})])
    async def terminal(request):
        return response
    request = ModelRequest(messages=[], tools=[], response_schema=Summary.model_json_schema())
    assert asyncio.run(SubagentOutputMiddleware(ResultLimits()).wrap_model_call(request, terminal)) == response


def test_provider_schema_rejection_has_explicit_nonretryable_child_error():
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentOutputMiddleware
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits
    from finance_multiagent.harness.ports.models import StructuredOutputError
    calls = []
    async def terminal(request):
        calls.append(request)
        raise StructuredOutputError('schema rejected')
    with pytest.raises(DomainError) as error:
        asyncio.run(SubagentOutputMiddleware(ResultLimits()).wrap_model_call(ModelRequest([], []), terminal))
    assert error.value.code == 'subagent_result_invalid'
    assert not error.value.retryable and len(calls) == 1


def test_result_rejection_is_observable_without_logging_result_body():
    from finance_multiagent.harness.capabilities.telemetry.middleware import TelemetryMiddleware
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentOutputMiddleware
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, Summary
    from finance_multiagent.harness.core.middleware import compose
    events = []
    async def terminal(request):
        return ModelResponse(content='private financial data' * 1000)
    chain = [TelemetryMiddleware(events.append, run_id='r'), SubagentOutputMiddleware(ResultLimits())]
    with pytest.raises(DomainError):
        asyncio.run(compose(chain, 'wrap_model_call', terminal)(
            ModelRequest([], [], response_schema=Summary.model_json_schema())))
    assert events[-1]['error_code'] == 'subagent_result_limit'
    assert 'private financial data' not in str(events)
