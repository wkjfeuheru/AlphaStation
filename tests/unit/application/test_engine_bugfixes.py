import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from finance_multiagent.infrastructure.persistence.models.models import ApiIdempotency
from finance_multiagent.shared.errors import DomainError


def test_plan_input_name_requires_a_string():
    from finance_multiagent.harness.capabilities.planning.graph import validate_graph

    task = {"task_key": "research", "input_bindings": {"ticker": {"kind": "plan_input", "name": 1}}}
    with pytest.raises(DomainError, match="无效的计划输入绑定"):
        validate_graph([task])


def test_old_non_string_plan_input_is_a_binding_error():
    from finance_multiagent.application.research.task_worker import inputs_for

    task = SimpleNamespace(input_bindings={"ticker": {"kind": "plan_input", "name": 1}})
    with pytest.raises(DomainError, match="无效的计划输入绑定"):
        inputs_for(SimpleNamespace(inputs={"ticker": "TEST"}), task, {}, None)


def test_scheduler_processes_candidates_in_independent_transactions(monkeypatch):
    from finance_multiagent.application.research import task_worker as engine

    bad, good = uuid4(), uuid4()
    scan, first, second = Mock(), Mock(), Mock()
    scan.scalars.return_value = [bad, good]
    second.scalars.return_value = []
    dbs = [scan, first, second]

    def factory():
        return lambda: MockContext(dbs.pop(0))

    def lock(db, plan_id):
        if plan_id == bad:
            raise RuntimeError("fixture transaction failed")
        return SimpleNamespace(id=plan_id, status="running")

    monkeypatch.setattr(engine, "session_factory", factory)
    monkeypatch.setattr(engine.plans, "locked", lock)
    monkeypatch.setattr(engine, "agent_counts", lambda _: {})
    monkeypatch.setattr(engine, "running_plan_count", lambda _: 0)
    monkeypatch.setattr(engine, "claim", lambda db, p, counts: [(p.id, "task", "attempt")])
    pool = Mock()
    engine.schedule_tick(pool)
    first.commit.assert_not_called()
    second.commit.assert_called_once()
    pool.submit.assert_called_once_with(engine.dispatch, (good, "task", "attempt"))


class MockContext:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *exc):
        return False


def test_terminal_transition_locks_thread_before_turn_and_reloads_status(monkeypatch):
    from finance_multiagent.application.conversations import runner

    thread_id, turn_id = uuid4(), uuid4()
    seen = []

    def lock_thread(session, ident):
        seen.append(("thread", ident))

    def load(model, ident, **options):
        assert options.get("with_for_update")
        seen.append(("turn", ident))
        assert options.get("populate_existing")
        return SimpleNamespace(status="succeeded")

    monkeypatch.setattr(runner, "lock_thread", lock_thread)
    session = Mock()
    session.get.side_effect = load
    runner._terminal(session, SimpleNamespace(id=turn_id, thread_id=thread_id), "failed", "late", "internal_error")
    assert seen == [("thread", thread_id), ("turn", turn_id)]
    session.commit.assert_not_called()


def test_sse_replays_all_batches_before_reading_live_messages(monkeypatch):
    from finance_multiagent.application.api import stream

    cursors = []

    def read(_thread_id, cursor):
        cursors.append(cursor)
        return [{"seq": seq, "persistent": True, "event": "turn.completed"}
                for seq in range(cursor + 1, min(cursor + 200, 405) + 1)]

    pubsub = Mock()
    pubsub.get_message.side_effect = [
        {"type": "subscribe"},
        AssertionError("live polling began before the backlog was drained"),
    ]
    client = Mock()
    client.pubsub.return_value = pubsub
    monkeypatch.setattr(stream, "redis_client", lambda: client)
    monkeypatch.setattr(stream, "_replay", read)

    async def consume():
        req = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
        frames = stream._events(uuid4(), 0, req)
        try:
            return [await anext(frames) for _ in range(405)]
        finally:
            await frames.aclose()

    result = asyncio.run(consume())
    assert [int(frame.splitlines()[0].removeprefix("id: ")) for frame in result] == list(range(1, 406))
    assert cursors[:3] == [0, 200, 400]


def test_create_thread_replays_first_response_with_same_key(monkeypatch):
    from finance_multiagent.application.api.deps import db_session
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.conversations import threads

    session = Mock()
    user = SimpleNamespace(id=uuid4())
    workspace = SimpleNamespace(id=uuid4(), status="active")
    receipts, created = [], []

    def add(obj):
        if isinstance(obj, ApiIdempotency):
            receipts.append(obj)
        else:
            created.append(obj)

    session.add.side_effect = add
    session.scalar.side_effect = lambda query: receipts[-1] if receipts else None
    monkeypatch.setattr(threads, "current_user", lambda s: user)
    monkeypatch.setattr(threads, "owned_workspace", lambda *a, **k: workspace)
    monkeypatch.setattr(threads, "record", lambda *a, **k: None)
    monkeypatch.setitem(app.dependency_overrides, db_session, lambda: session)
    monkeypatch.setenv("FMA_AUTH_MODE", "local")
    client = TestClient(app)
    headers = {"Idempotency-Key": "thread-retry-1"}
    body = {"workspace_id": "fixture", "title": "原始标题"}
    first = client.post("/api/v1/threads", json=body, headers=headers)
    repeat = client.post("/api/v1/threads", json=body, headers=headers)
    conflict = client.post("/api/v1/threads", json={**body, "title": "另一标题"}, headers=headers)
    assert first.status_code == repeat.status_code == 201
    assert first.json() == repeat.json()
    assert repeat.headers["Idempotent-Replay"] == "true"
    assert repeat.headers["Location"] == first.headers["Location"]
    assert conflict.status_code == 409
    assert len(created) == 1


def test_plan_create_receipt_replays_by_provider_call_id(monkeypatch):
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.application.research import tools as research

    db = Mock()
    turn = SimpleNamespace(id=uuid4(), workspace_id=uuid4(), thread_id=uuid4(), skill_binding=None)
    plan = SimpleNamespace(id=uuid4(), status="planned")
    create = Mock(return_value=plan)
    receipts = []
    db.scalar.side_effect = lambda query: receipts[-1] if receipts else None
    db.add.side_effect = receipts.append
    monkeypatch.setattr(research.plans, "create", create)
    monkeypatch.setattr(research, "session_factory", lambda: lambda: MockContext(db))
    tool = research.make_plan_tool(turn, lambda: False)
    token = tool_call_id.set("provider-call-id")
    try:
        body = {"execution_mode": "delegated", "mode_rationale": "reason", "question": "test"}
        first = json.loads(tool.invoke(body))
        repeat = json.loads(tool.invoke(body))
        conflict = json.loads(tool.invoke({**body, "question": "different"}))
    finally:
        tool_call_id.reset(token)
    assert first == repeat and first["ok"]
    assert conflict["error"] == "idempotency_conflict"
    assert len(receipts) == 1
    create.assert_called_once()


def test_native_agent_binds_host_call_id_only_during_invocation():
    from support.native_fixtures import ScriptedModel as FakeMessagesListChatModel
    from finance_multiagent.harness.core.messages import AIMessage
    from support.native_fixtures import MemoryCheckpoints as InMemorySaver

    from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.harness.runtime.invocations import tool_call_id

    class FixtureModel(FakeMessagesListChatModel):
        def bind_tools(self, _tools, **_kwargs):
            return self

    seen = []

    def invoke(_args):
        seen.append(tool_call_id.get())
        return "created"

    result = run_agent(
        mode="turn", tools=[ToolCall("capture", "Create plan", {"type": "object", "properties": {}}, invoke)],
        checkpoint_thread="test-tool-call-id", user_text="start",
        on_token=lambda *_: None, should_stop=lambda: False,
        model=FixtureModel(responses=[
            AIMessage(content="", tool_calls=[{"id": "load-id", "name": "tool_search", "args": {"query": "capture"}}]),
            AIMessage(content="", tool_calls=[{"id": "provider-id", "name": "capture", "args": {}}]),
            AIMessage(content="complete"),
        ]),
        saver=InMemorySaver(),
    )
    assert result[0] == "complete"
    assert len(seen) == 1 and seen[0].endswith(":2:provider-id")
    assert tool_call_id.get() is None


def test_task_graph_steps_allow_more_than_three_model_tool_cycles():
    from support.native_fixtures import ScriptedModel as FakeMessagesListChatModel
    from finance_multiagent.harness.core.messages import AIMessage
    from support.native_fixtures import MemoryCheckpoints as InMemorySaver

    from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
    from finance_multiagent.application.runtime import run_agent

    class FixtureModel(FakeMessagesListChatModel):
        def bind_tools(self, _tools, **_kwargs):
            return self

    answer, _, _ = run_agent(
        mode="task", tools=[ToolCall("check", "check data", {"type": "object", "properties": {}},
                                    lambda _: "checked")],
        checkpoint_thread="task-tool-cycles", user_text="begin", on_token=lambda *_: None,
        should_stop=lambda: False, saver=InMemorySaver(),
        model=FixtureModel(responses=[
            *[AIMessage(content="", tool_calls=[{"id": str(i), "name": "check", "args": {}}]) for i in range(5)],
            AIMessage(content="complete"),
        ]),
    )
    assert answer == "complete"


def test_schedule_tick_limits_running_plans_to_three(monkeypatch):
    from finance_multiagent.application.research import task_worker as engine

    plan_id = uuid4()
    plan = SimpleNamespace(id=plan_id, status="planned")
    scan, per_plan = Mock(), Mock()
    scan.scalars.return_value = [plan_id]
    sessions = [scan, per_plan]
    monkeypatch.setattr(engine, "session_factory", lambda: lambda: MockContext(sessions.pop(0)))
    monkeypatch.setattr(engine, "agent_counts", lambda _: {})
    monkeypatch.setattr(engine, "running_plan_count", lambda _: 3)
    monkeypatch.setattr(engine.plans, "locked", lambda *_: plan)
    monkeypatch.setattr(engine, "claim", Mock(return_value=[]))
    monkeypatch.setattr(engine.plans, "event", Mock())
    pool = Mock()
    engine.schedule_tick(pool)
    assert plan.status == "planned"
    engine.claim.assert_not_called()
    engine.plans.event.assert_not_called()
    pool.submit.assert_not_called()


def test_slot_available_ignores_internal_and_enforces_limits():
    from finance_multiagent.application.research.task_worker import slot_available

    agent = SimpleNamespace(kind="agent", profile="leader")
    internal = SimpleNamespace(kind="gate", profile=None)
    assert slot_available(agent, {"__total__": 3}, 0)
    assert not slot_available(agent, {"__total__": 4}, 0)
    assert not slot_available(agent, {"__total__": 1}, 4)
    assert not slot_available(agent, {"__total__": 1, "leader": 3}, 0)
    assert slot_available(internal, {"__total__": 99}, 99)


@pytest.mark.parametrize("error", [RuntimeError("provider failed"),
                                   DomainError("output_contract_violation", "bad verdict"),
                                   DomainError("internal_error", "runtime")])
def test_review_runtime_errors_retry_then_wait_for_attention(monkeypatch, error):
    from finance_multiagent.application.research import task_worker as engine

    plan = SimpleNamespace(source="workflow", template_name="report_comment",
                           activated_optional_task_keys=["review"])
    task = SimpleNamespace(id=uuid4(), task_key="review", kind="agent", attempts=3, max_attempts=3,
                           status="RUNNING", last_error=None, ended_at=None, updated_at=None,
                           waiting_reason=None)
    run = SimpleNamespace(id=uuid4(), status="running", error=None, ended_at=None,
                          lease_expires_at=None, attempt=3)
    monkeypatch.setattr(engine.plans, "event", Mock())
    engine.fail(Mock(), plan, task, run, engine.dispatch_error(plan, task, error))
    assert task.status == "WAITING" and task.waiting_reason == "needs_attention"
    assert task.last_error == "review_runtime_failed"


def test_review_resource_error_stays_failed(monkeypatch):
    from finance_multiagent.application.research import task_worker as engine

    plan = SimpleNamespace(source="workflow", template_name="report_comment",
                           activated_optional_task_keys=["review"])
    task = SimpleNamespace(id=uuid4(), task_key="review", kind="agent", attempts=3, max_attempts=3,
                           status="RUNNING", last_error=None, ended_at=None, updated_at=None,
                           waiting_reason=None)
    run = SimpleNamespace(id=uuid4(), status="running", error=None, ended_at=None,
                          lease_expires_at=None, attempt=3)
    monkeypatch.setattr(engine.plans, "event", Mock())
    engine.fail(Mock(), plan, task, run,
                engine.dispatch_error(plan, task, DomainError("budget_exceeded", "超出预算")))
    assert task.status == "FAILED" and task.waiting_reason is None
    assert task.last_error == "budget_exceeded"


def test_tool_event_locks_thread_before_append(monkeypatch):
    from finance_multiagent.application.conversations import runner

    order = []
    session, turn = Mock(), SimpleNamespace(id=uuid4(), thread_id=uuid4(), workspace_id=uuid4())
    monkeypatch.setattr(runner, "lock_thread", lambda *_: order.append("lock"))
    append = Mock(side_effect=lambda *_args, **_kwargs: order.append("append") or {"seq": 1})
    monkeypatch.setattr(runner, "append_event", append)
    assert runner._tool_event(session, turn, "tool.called", {"x": 1}) == {"seq": 1}
    assert order == ["lock", "append"]
    append.assert_called_once_with(
        session, workspace_id=turn.workspace_id, thread_id=turn.thread_id,
        turn_id=turn.id, event_type="tool.called", fields={"x": 1},
    )

