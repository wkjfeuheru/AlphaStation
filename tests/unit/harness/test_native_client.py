
from pydantic import BaseModel


def test_native_auxiliary_client_uses_budget_and_structured_contract(monkeypatch):
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.harness.capabilities.budget.service import UsageCallback

    class Shape(BaseModel):
        answer: int

    calls = []
    class Budget:
        def reserve(self, *args): calls.append(("reserve", args))
        def settle(self, *args): calls.append(("settle", args))
        def mark_unknown(self, *args): calls.append(("unknown", args))

    async def complete(self, request, context):
        assert request.response_schema["properties"]["answer"]["type"] == "integer"
        assert request.messages == [{"role": "user", "content": "question"}]
        return ModelResponse(structured={"answer": 42}, usage={"input_tokens": 5, "output_tokens": 2})

    monkeypatch.setattr(NativeChatModel, "complete", complete)
    result = NativeChatModel("fixture", "key", "https://invalid.example").with_structured_output(
        Shape, include_raw=True).invoke([("human", "question")],
            config={"callbacks": [UsageCallback(Budget(), "standard", 4096)]})
    assert result["parsed"].answer == 42
    assert [kind for kind, _ in calls] == ["reserve", "settle"]


def test_message_conversion_keeps_native_tool_calls_and_pair_identity():
    from finance_multiagent.harness.core.messages import AIMessage
    from finance_multiagent.harness.core.messages import ToolMessage
    from finance_multiagent.harness.core.messages import to_wire
    from finance_multiagent.harness.core.messages import from_wire
    request = AIMessage(content="", tool_calls=[{"id": "a", "name": "read", "args": {"path": "x"}}])
    reply = ToolMessage(content="value", tool_call_id="a")
    assert to_wire(request)["tool_calls"] == [{"id": "a", "name": "read", "arguments": {"path": "x"}}]
    assert from_wire(to_wire(reply)).tool_call_id == "a"


def test_application_client_runs_actual_sdk_with_no_framework(monkeypatch):
    import json
    import httpx2
    import openai
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    real_client = openai.AsyncOpenAI

    def respond(request):
        body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
                "choices": [{"index": 0, "delta": {"content": "native"}, "finish_reason": "stop"}]}
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                              content="data: " + json.dumps(body) + "\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: real_client(**kw,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond))))
    model = NativeChatModel("fixture", "key", "https://fixture.invalid/v1")
    assert model.invoke([("human", "hello")]).content == "native"
