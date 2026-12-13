from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from finance_multiagent.composition import worker


class SessionContext:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_):
        return False


def _factory(session):
    return lambda: (lambda: SessionContext(session))


def test_run_one_ignores_deleted_turn(monkeypatch):
    session = Mock()
    session.get.return_value = None
    executed = Mock()
    monkeypatch.setattr(worker, "session_factory", _factory(session))
    monkeypatch.setattr(worker, "claim_turn", lambda *_: uuid4())
    monkeypatch.setattr(worker, "execute_turn", executed)
    worker._run_one({"turn_id": str(uuid4())})
    executed.assert_not_called()


def test_run_one_refuses_missing_workspace(monkeypatch):
    from finance_multiagent.application.conversations import runner
    turn = SimpleNamespace(workspace_id=uuid4(), input_json={"initiator_id":str(uuid4())})
    terminal = Mock()
    monkeypatch.setattr(runner, "_terminal", terminal)
    session = Mock()
    session.get.side_effect = lambda model, _: turn if model is worker.Turn else None
    seen = []
    monkeypatch.setattr(worker, "session_factory", _factory(session))
    monkeypatch.setattr(worker, "claim_turn", lambda *_: uuid4())
    monkeypatch.setattr(worker, "execute_turn", lambda *_: seen.append(worker.actor_id.get()))
    worker._run_one({"turn_id": str(uuid4())})
    assert seen == []
    _, _, status, _, code, _ = terminal.call_args.args
    assert (status, code) == ("failed", "permission_denied")