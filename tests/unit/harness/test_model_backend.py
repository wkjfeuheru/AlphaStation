import asyncio
import json
from importlib.util import find_spec

import httpx2
from openai import AsyncOpenAI
import pytest

from finance_multiagent.harness.core.contracts import ModelRequest
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext


def backend_type():
    assert find_spec("finance_multiagent.infrastructure"), "infrastructure adapters are missing"
    from finance_multiagent.infrastructure.models.openai import OpenAIBackend
    return OpenAIBackend


def run_chunks(chunks, request=None):
    Backend = backend_type()
    observed, events = [], []

    def respond(req):
        observed.append(json.loads(req.content))
        body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    async def run():
        async with AsyncOpenAI(api_key="test-only", base_url="https://fixture.invalid/v1", max_retries=0,
                              http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond))) as client:
            backend = Backend(client, model="fixture")
            context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main"), on_event=events.append)
            return await backend.complete(request or ModelRequest(messages=[], tools=[], attempt_id="attempt"), context)

    return asyncio.run(run()), observed, events


def chunk(delta, finish=None):
    return {"id": "completion", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def test_sdk_stream_joins_tool_arguments_and_reports_final_usage():
    result, sent, events = run_chunks([
        chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "call-1", "type": "function",
               "function": {"name": "read", "arguments": '{"path":'}}]}),
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": '"a.txt"}'}}]}, "tool_calls"),
        {"id": "completion", "object": "chat.completion.chunk", "created": 1, "model": "fixture", "choices": [],
         "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}},
    ])
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert result.tool_calls[0].id == "call-1"
    assert result.usage == {"input_tokens": 11, "output_tokens": 5}
    assert sent[0]["stream"] is True


def test_text_stream_events_are_associated_with_attempt():
    result, sent, events = run_chunks([chunk({"content": "hel"}), chunk({"content": "lo"}, "stop")])
    assert result.content == "hello"
    assert [e["text"] for e in events if e["type"] == "model.delta"] == ["hel", "lo"]
    assert all(e["attempt_id"] == "attempt" for e in events)


def test_host_message_identity_does_not_leak_into_provider_payload():
    _, sent, _ = run_chunks([chunk({"content": "ok"}, "stop")],
                           ModelRequest(messages=[{"role": "user", "content": "x", "id": "steer-1"}], tools=[]))
    assert sent[0]["messages"] == [{"role": "user", "content": "x"}]


def test_truncated_tool_arguments_never_become_executable_calls():
    result, _, _ = run_chunks([chunk({"tool_calls": [{"index": 0, "id": "c", "type": "function",
                                      "function": {"name": "read", "arguments": '{"p"'}}]}, "length")])
    assert result.finish_reason == "length"
    assert result.tool_calls == []


def test_stream_without_finish_reason_is_failure_not_success():
    with pytest.raises(ValueError, match="incomplete"):
        run_chunks([chunk({"content": "partial"})])


def test_structured_output_is_validated_and_not_dispatched_as_business_tool():
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
              "additionalProperties": False}
    request = ModelRequest(messages=[], tools=[], response_schema=schema)
    result, sent, _ = run_chunks([chunk({"tool_calls": [{"index": 0, "id": "out", "type": "function",
                                       "function": {"name": "__harness_result", "arguments": '{"ok": true}'}}]},
                                      "tool_calls")], request)
    assert result.structured == {"ok": True}
    assert result.tool_calls == []
    assert sent[0]["tools"][0]["function"]["name"] == "__harness_result"


def test_invalid_structured_output_fails_instead_of_returning_empty_data():
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    with pytest.raises(ValueError, match="schema"):
        run_chunks([chunk({"tool_calls": [{"index": 0, "id": "out", "type": "function",
                        "function": {"name": "__harness_result", "arguments": '{}'}}]}, "tool_calls")],
                   ModelRequest(messages=[], tools=[], response_schema=schema))


def test_malformed_arguments_keep_provider_usage_for_settlement():
    with pytest.raises(ValueError) as error:
        run_chunks([chunk({"tool_calls": [{"index": 0, "id": "out", "type": "function",
            "function": {"name": "read", "arguments": '{broken'}}]}, "tool_calls"),
            {"id": "completion", "object": "chat.completion.chunk", "created": 1, "model": "fixture", "choices": [],
             "usage": {"prompt_tokens": 17, "completion_tokens": 9, "total_tokens": 26}}])
    assert error.value.usage == {"input_tokens": 17, "output_tokens": 9}


def result_delta(arguments):
    return {"index": 0, "id": "out", "type": "function",
            "function": {"name": "__harness_result", "arguments": arguments}}


@pytest.mark.parametrize("reason,delta", [
    ("missing", {"content": "PRIVATE_VALUE"}),
    ("invalid_json", {"tool_calls": [result_delta("{PRIVATE_VALUE")]}),
    ("invalid_json", {"tool_calls": [result_delta('{"ok":1,"ok":2}')]}),
    ("not_object", {"tool_calls": [result_delta("[]")]}),
    ("schema", {"tool_calls": [result_delta('{"ok":"PRIVATE_VALUE"}')]}),
    ("mixed", {"tool_calls": [result_delta("{}"), {"index": 1, "id": "p", "type": "function",
              "function": {"name": "execute_code", "arguments": "{}"}}]}),
])
def test_ptc_final_repair_forces_result_only_and_meters_both_attempts(reason, delta):
    from finance_multiagent.harness.capabilities.ptc.middleware import can_repair_result
    from finance_multiagent.harness.runtime.model_calls import ModelGateway

    observed, events, reservations, settlements = [], [], [], []
    usage = {"id": "usage", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
             "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}}

    def respond(req):
        observed.append(json.loads(req.content))
        response = delta if len(observed) == 1 else {"tool_calls": [result_delta('{"ok":true}')]}
        chunks = (chunk(response, "stop" if "content" in response else "tool_calls"), usage)
        body = "".join("data: " + json.dumps(item) + "\n\n" for item in chunks) + "data: [DONE]\n\n"
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    class Ledger:
        def reserve(self, key, *args):
            reservations.append(key)

        def settle(self, key, prompt, completion, elapsed):
            settlements.append((key, prompt, completion))

    async def run():
        async with AsyncOpenAI(api_key="test-only", base_url="https://fixture.invalid/v1", max_retries=0,
                              http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond))) as client:
            backend = backend_type()(client, model="fixture")
            gateway = ModelGateway(backend, ledger=Ledger(), tier="standard", window=64000,
                                   repair_policy=can_repair_result)
            context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main"), on_event=events.append)
            request = ModelRequest(messages=[
                {"role": "assistant", "tool_calls": [{"id": "p", "name": "execute_code", "arguments": {}}]},
                {"role": "tool", "tool_call_id": "p", "content": '{"summary":"verified","missing":[]}'}
            ], tools=[{"name": "execute_code", "parameters": {"type": "object"}}],
                response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})
            return await gateway.complete(request, context)

    result = asyncio.run(run())
    assert result.structured == {"ok": True} and not result.tool_calls
    assert result.usage == {"input_tokens": 22, "output_tokens": 10}
    assert len(observed) == len(set(reservations)) == 2
    assert settlements == [(key, 11, 5) for key in reservations]
    repair = observed[1]
    assert repair["messages"][-2:] == observed[0]["messages"]
    assert [item["function"]["name"] for item in repair["tools"]] == ["__harness_result"]
    assert repair["tool_choice"]["function"]["name"] == "__harness_result"
    assert len(events) == 1 and events[0]["error_code"] == "structured_output_" + reason
    assert "PRIVATE_VALUE" not in json.dumps([events, repair])
