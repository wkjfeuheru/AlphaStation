from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from finance_multiagent.harness.core.messages import AIMessage
from support.native_fixtures import ScriptedModel as FakeMessagesListChatModel
from support.native_fixtures import MemoryCheckpoints as InMemorySaver

from finance_multiagent.application.conversations import runner
from finance_multiagent.shared.clock import now
from finance_multiagent.application.runtime import run_agent


def test_old_attempt_cannot_complete_reclaimed_turn(monkeypatch):
    old, current = uuid4(), uuid4()
    row = SimpleNamespace(id=uuid4(), thread_id=uuid4(), status="running", lease_token=current,
                          heartbeat_at=now(), steers=[])
    monkeypatch.setattr(runner, "_lock_turn", lambda *_: row)
    session = Mock()
    runner._succeed(session, row, "late", {}, None, old)
    assert row.status == "running"
    session.commit.assert_not_called()


def test_expired_attempt_cannot_fail_current_turn(monkeypatch):
    token = uuid4()
    row = SimpleNamespace(id=uuid4(), thread_id=uuid4(), status="running", lease_token=token,
                          heartbeat_at=now() - timedelta(minutes=5))
    monkeypatch.setattr(runner, "_lock_turn", lambda *_: row)
    db = Mock()
    runner._terminal(db, row, "failed", "late", "upstream_timeout", token)
    assert row.status == "running"
    db.commit.assert_not_called()


def test_before_model_includes_pending_steer_in_checkpoint():
    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    saver = InMemorySaver()
    answer, _, _ = run_agent(mode="turn", tools=[], checkpoint_thread="steer-test", user_text="begin",
                             on_token=lambda *_: None, should_stop=lambda: False,
                             model=Model(responses=[AIMessage(content="done")]), saver=saver,
                             read_steers=lambda: [{"role":"user", "content":"新增要求", "id":"steer-1"}])
    assert answer == "done"
    messages = saver.get({"configurable":{"thread_id":"steer-test"}})["channel_values"]["messages"]
    assert [m.content for m in messages if m.type == "human"] == ["begin", "新增要求"]




def test_stale_tokens_are_never_published(monkeypatch):
    from finance_multiagent.application.conversations import queue as turn_queue
    from contextlib import nullcontext
    import pytest

    old = uuid4()
    turn = SimpleNamespace(id=uuid4(), thread_id=uuid4(), lease_token=old)
    row = SimpleNamespace(status="running", lease_token=uuid4(), heartbeat_at=now())
    db = Mock()
    db.execute.return_value.first.return_value = row
    monkeypatch.setattr(turn_queue, "lock_thread", lambda *_: None)
    monkeypatch.setattr(runner, "session_factory", lambda:lambda:nullcontext(db), raising=False)
    publish = Mock()
    monkeypatch.setattr(runner, "_live", publish)
    with pytest.raises(turn_queue.LeaseLost):
        runner._token(turn, "obsolete", 1, old)
    publish.assert_not_called()



def test_reclaimed_turn_reuses_committed_plan_with_new_model_call_id(monkeypatch):
    import json
    from contextlib import nullcontext
    from finance_multiagent.application.research import tools as research
    from finance_multiagent.shared.serialization import digest

    turn = SimpleNamespace(id=uuid4(), thread_id=uuid4(), workspace_id=uuid4(), skill_binding=None)
    args = {"execution_mode":"delegated", "mode_rationale":"research", "question":"sales"}
    ack = {"ok":True, "plan_id":"pl_prior", "status":"planned"}
    old = {digest(args).removeprefix("sha256:"):ack}
    session = Mock()
    session.scalar.return_value = None
    monkeypatch.setattr(research, "session_factory", lambda:lambda:nullcontext(session))
    create = Mock(side_effect=AssertionError("duplicate plan"))
    monkeypatch.setattr(research.plans, "create", create)
    result = research.make_plan_tool(turn, lambda:False, recovered=old).invoke(args)
    assert json.loads(result) == ack
    create.assert_not_called()
