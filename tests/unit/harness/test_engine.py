import asyncio
from copy import deepcopy
from importlib.util import find_spec

import pytest

from support.native_fixtures import MemoryCheckpoints


def api():
    assert find_spec("finance_multiagent.harness"), "native harness is not implemented"
    from finance_multiagent.harness.core.engine import AgentEngine
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.harness.core.contracts import ToolResult
    return AgentEngine, RunContext, RuntimeContext, ModelResponse, ToolResult


class Model:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    async def complete(self, request, context):
        self.requests.append(deepcopy(request))
        return next(self.responses)


class Dispatcher:
    def __init__(self, result_type):
        self.result_type = result_type
        self.executed = []
        self.wait = False

    async def describe(self, state, context):
        return [{"name": "read", "description": "read", "parameters": {"type": "object"}}]

    async def execute(self, call, context):
        self.executed.append(call.id)
        if self.wait:
            return self.result_type(status="waiting", wait_ref="approval-1")
        return self.result_type(content={"value": call.arguments["value"] * 2})


def setup(responses):
    Engine, Run, Runtime, Response, Result = api()
    model, dispatcher, store = Model(responses(Response)), Dispatcher(Result), MemoryCheckpoints()
    context = Runtime(run=Run(workspace_id="w", user_id="u", run_id="r", namespace="w:r", role="main"))
    return Engine(model=model, dispatcher=dispatcher, checkpoints=store), context, model, dispatcher, store


def test_tool_roundtrip_preserves_pairing_and_accumulates_usage():
    engine, context, model, dispatcher, store = setup(lambda Response: [
        Response(content="", tool_calls=[{"id": "c1", "name": "read", "arguments": {"value": 3}}],
                 usage={"input_tokens": 8, "output_tokens": 2}),
        Response(content="six", usage={"input_tokens": 12, "output_tokens": 1}),
    ])
    outcome = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "double 3"}]))
    assert outcome.status == "completed"
    assert outcome.answer == "six"
    assert outcome.usage == {"input_tokens": 20, "output_tokens": 3}
    assert dispatcher.executed == ["c1"]
    assert model.requests[1].messages[-1]["tool_call_id"] == "c1"
    assert model.requests[1].messages[-1]["content"] == '{"value": 6}'
    assert store.rows["w:r"]["phase"] == "terminal"


def test_resume_completed_checkpoint_does_not_repeat_model_or_tools():
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(content="done")])
    first = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "hello"}]))
    second = asyncio.run(engine.run(context, resume=True))
    assert second.answer == first.answer == "done"
    assert len(model.requests) == 1


def test_waiting_is_persisted_and_resumed_at_tool_without_repeating_model():
    engine, context, model, dispatcher, store = setup(lambda Response: [
        Response(tool_calls=[{"id": "c", "name": "read", "arguments": {"value": 4}}]),
        Response(content="eight"),
    ])
    dispatcher.wait = True
    waiting = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "read"}]))
    assert waiting.status == "waiting"
    assert waiting.wait_ref == "approval-1"
    assert len(model.requests) == 1
    dispatcher.wait = False
    finished = asyncio.run(engine.run(context, resume=True))
    assert finished.status == "completed"
    assert finished.answer == "eight"
    assert len(model.requests) == 2


def test_duplicate_tool_ids_fail_before_any_tool_is_executed():
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(tool_calls=[
        {"id": "same", "name": "read", "arguments": {"value": 1}},
        {"id": "same", "name": "read", "arguments": {"value": 2}},
    ])])
    with pytest.raises(ValueError, match="duplicate"):
        asyncio.run(engine.run(context, messages=[{"role": "user", "content": "read"}]))
    assert dispatcher.executed == []


def test_limit_is_partial_not_success_and_does_not_send_extra_request():
    engine, context, model, dispatcher, store = setup(lambda Response: [
        Response(tool_calls=[{"id": "c", "name": "read", "arguments": {"value": 4}}]),
    ])
    engine.max_model_calls = 1
    outcome = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "read"}]))
    assert outcome.status == "partial"
    assert outcome.reason == "model_call_limit"
    assert len(model.requests) == 1


def test_state_delta_is_namespaced_and_cannot_mutate_engine_messages():
    Engine, Run, Runtime, Response, Result = api()
    from finance_multiagent.harness.core.middleware import BaseMiddleware

    class Capability(BaseMiddleware):
        name = "example"

        async def before_model(self, state, context):
            state["messages"].clear()  # A snapshot, never the engine's list.
            return {"count": 2}

    model, store = Model([Response(content="ok")]), MemoryCheckpoints()
    engine = Engine(model=model, dispatcher=Dispatcher(Result), checkpoints=store, middleware=[Capability()])
    context = Runtime(run=Run(workspace_id="w", user_id="u", run_id="r", namespace="w:r", role="main"))
    asyncio.run(engine.run(context, messages=[{"role": "user", "content": "keep me"}]))
    assert model.requests[0].messages == [{"role": "user", "content": "keep me"}]
    assert store.rows["w:r"]["capability_state"] == {"example": {"count": 2}}


def test_unknown_write_outcome_stops_before_another_model_request():
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(tool_calls=[
        {"id": "write", "name": "read", "arguments": {"value": 1}}])])

    async def unknown(call, context):
        return dispatcher.result_type(status="unknown_outcome", error="UNKNOWN_OUTCOME")

    dispatcher.execute = unknown
    result = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "write"}]))
    assert result.status == "partial" and result.reason == "unknown_tool_outcome"
    assert len(model.requests) == 1


def test_crash_after_final_response_does_not_send_model_request_on_resume():
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(content="durable final")])
    commit = store.commit

    async def crash(namespace, state, revision):
        if state["phase"] == "terminal":
            raise ConnectionError("database unavailable at terminal commit")
        return await commit(namespace, state, revision)

    store.commit = crash
    with pytest.raises(ConnectionError):
        asyncio.run(engine.run(context, messages=[{"role": "user", "content": "question"}]))
    store.commit = commit
    result = asyncio.run(engine.run(context, resume=True))
    assert result.answer == "durable final"
    assert len(model.requests) == 1


def test_durable_steers_are_deduplicated_and_continue_completed_invocation():
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(content="one"), Response(content="two")])
    inputs = [{"role": "user", "content": "steer", "id": "s1"}]
    engine.input_source = lambda: inputs
    asyncio.run(engine.run(context, messages=[{"role": "user", "content": "begin"}]))
    result = asyncio.run(engine.run(context, resume=True, continue_run=True,
                                    messages=[{"role": "user", "content": "next", "id": "s2"}]))
    assert result.answer == "two"
    assert [m["content"] for m in model.requests[-1].messages if m["role"] == "user"] == ["begin", "steer", "next"]


def test_lease_replacement_can_resume_same_authorized_namespace():
    from dataclasses import replace
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(content="saved")])
    asyncio.run(engine.run(context, messages=[{"role": "user", "content": "question"}]))
    replacement = replace(context, run=replace(context.run, run_id="replacement-attempt"))
    result = asyncio.run(engine.run(replacement, resume=True))
    assert result.answer == "saved" and len(model.requests) == 1


def test_other_user_cannot_resume_namespace():
    from dataclasses import replace
    engine, context, model, dispatcher, store = setup(lambda Response: [Response(content="private")])
    asyncio.run(engine.run(context, messages=[{"role": "user", "content": "question"}]))
    other = replace(context, run=replace(context.run, user_id="other"))
    with pytest.raises(PermissionError):
        asyncio.run(engine.run(other, resume=True))
