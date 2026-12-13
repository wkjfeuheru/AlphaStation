import pytest
from finance_multiagent.shared.errors import DomainError


def test_resume_uses_checkpoint_without_inserting_a_second_user_request(monkeypatch):
    from finance_multiagent.application import runtime
    from support.native_fixtures import ScriptedModel, MemoryCheckpoints
    store, model = MemoryCheckpoints(), ScriptedModel(responses=["done"])
    kwargs = dict(mode="task", tools=[], checkpoint_thread="plan:one", user_text="original request",
                  on_token=lambda *_: None, should_stop=lambda: False, model=model, saver=store, prompt="test")
    first = runtime.run_agent(**kwargs)
    second = runtime.run_agent(**kwargs, resume_checkpoint=True)
    assert first == second
    assert first[0] == "done"
    assert len(model.requests) == 1
    assert len([m for m in store.rows["plan:one"]["messages"] if m["role"] == "user"]) == 1


def test_cursor_rejects_tampering_and_other_scope(monkeypatch):
    from finance_multiagent.infrastructure.events import cursors as cursor
    monkeypatch.setenv('FMA_EVENT_CURSOR_KEY', 'isolated-test-secret')
    encoded = cursor.encode('plan', 'one', 'workspace', 'user', 7)
    assert cursor.decode(encoded, 'plan', 'one', 'workspace', 'user') == 7
    for token, owner in [(encoded, 'another-user'), (encoded + 'x', 'user')]:
        with pytest.raises(DomainError):
            cursor.decode(token, 'plan', 'one', 'workspace', owner)
