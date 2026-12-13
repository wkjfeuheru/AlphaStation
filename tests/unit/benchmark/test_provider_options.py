import asyncio
import json

import httpx2
import pytest
from openai import AsyncOpenAI

from finance_multiagent.harness.core.contracts import ModelRequest, RuntimeContext, RunContext


def test_official_non_thinking_option_reaches_wire_and_reservation(monkeypatch):
    from benchmarks.harness.providers import OfficialDeepSeekModel
    observed = []
    def respond(request):
        observed.append(json.loads(request.content))
        chunks = [
            {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-flash',
             'choices': [{'index': 0, 'delta': {'content': 'OK'}, 'finish_reason': 'stop'}]},
            {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-flash',
             'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12}},
        ]
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'},
            content=''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n')
    def client(**kwargs):
        assert kwargs['max_retries'] == 0
        return AsyncOpenAI(**kwargs, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))
    monkeypatch.setattr('openai.AsyncOpenAI', client)
    model = OfficialDeepSeekModel(model='deepseek-flash', api_key='test-only', base_url='https://api.deepseek.com')
    request = ModelRequest(messages=[{'role': 'user', 'content': 'OK'}], tools=[])
    context = RuntimeContext(RunContext('w', 'u', 'r', 'r', 'main'))
    response = asyncio.run(model.complete(request, context))
    assert response.content == 'OK' and response.usage['output_tokens'] == 2
    assert observed[0]['thinking'] == {'type': 'disabled'}
    assert model.request_size(request) == len(json.dumps(observed[0], ensure_ascii=False, allow_nan=False).encode()) + 256


def test_configuration_rejects_unsupported_thinking_mode(monkeypatch):
    from benchmarks.harness.providers import settings
    monkeypatch.setenv('MODEL_THINKING', 'invalid-mode')
    with pytest.raises(ValueError, match='MODEL_THINKING'):
        settings()


def test_default_provider_configuration_stays_unchanged(monkeypatch):
    from benchmarks.harness.providers import settings
    monkeypatch.delenv('MODEL_THINKING', raising=False)
    assert settings() == {'thinking': 'provider_default'}


def test_thinking_high_replays_protocol_history_without_exposing_it(monkeypatch):
    from benchmarks.harness.providers import OfficialDeepSeekModel, settings
    monkeypatch.setenv('MODEL_THINKING', 'enabled')
    monkeypatch.setenv('MODEL_REASONING_EFFORT', 'high')
    assert settings() == {'thinking': 'enabled', 'reasoning_effort': 'high'}
    observed = []
    marker = 'opaque-protocol-fixture'
    def respond(request):
        body = json.loads(request.content)
        observed.append(body)
        if len(observed) == 1:
            delta = {'tool_calls': [{'index': 0, 'id': 'tool-1', 'type': 'function',
                                    'function': {'name': 'echo', 'arguments': '{"n":7}'}}]}
            finish = 'tool_calls'
        else:
            delta, finish = {'content': 'done'}, 'stop'
        chunks = [
            {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-flash',
             'choices': [{'index': 0, 'delta': {'reasoning_content': marker}, 'finish_reason': None}]},
            {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-flash',
             'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]},
            {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-flash',
             'choices': [], 'usage': {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40,
                                     'completion_tokens_details': {'reasoning_tokens': 5}}},
        ]
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'},
            content=''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n')
    def client(**kwargs):
        return AsyncOpenAI(**kwargs, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))
    monkeypatch.setattr('openai.AsyncOpenAI', client)
    model = OfficialDeepSeekModel(model='deepseek-flash', api_key='test-only', base_url='https://api.deepseek.com', thinking='enabled')
    context = RuntimeContext(RunContext('w', 'u', 'r', 'r', 'main'))
    request = ModelRequest(messages=[{'role': 'user', 'content': 'echo'}], tools=[])
    response = asyncio.run(model.complete(request, context))
    assert marker not in response.model_dump_json() and marker not in str(model.metrics)
    messages = [*request.messages, {'role': 'assistant', 'content': response.content,
                'tool_calls': [c.model_dump(exclude={'logical_id'}) for c in response.tool_calls]},
                {'role': 'tool', 'tool_call_id': 'tool-1', 'content': '{"n":7}'}]
    followup = request.override(messages=messages)
    bound = model.request_size(followup)
    asyncio.run(model.complete(followup, context))
    assert 'reasoning_content' not in messages[1]
    assert observed[1]['messages'][1]['reasoning_content'] == marker
    assert observed[1]['thinking'] == {'type': 'enabled'} and observed[1]['reasoning_effort'] == 'high'
    assert bound == len(json.dumps(observed[1], ensure_ascii=False, allow_nan=False).encode()) + 256
    assert model.metrics['reasoning_tokens'] == 5


def test_thinking_request_does_not_force_named_tool_choice():
    from benchmarks.harness.providers import OfficialDeepSeekModel
    model = OfficialDeepSeekModel(model='deepseek-flash', api_key='test-only', base_url='https://api.deepseek.com', thinking='enabled')
    assert model._wire_options({'tool_choice': {'type': 'function', 'function': {'name': '__harness_result'}}})['tool_choice'] == 'auto'
    assert model._wire_options({}) == {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'}
