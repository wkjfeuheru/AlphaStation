from types import SimpleNamespace as Row
import pytest
from finance_multiagent.core.domain import DomainError


def test_resume_uses_checkpoint_without_inserting_a_second_user_request(monkeypatch):
    from finance_multiagent.agent import runtime
    seen = []
    state = Row(values={'messages': [Row(type='ai', content='done', usage_metadata={})]},
                config={'configurable': {'checkpoint_id': 'saved'}}, next=('tools',))
    class Agent:
        def get_state(self, config):
            return state
        def stream(self, value, config, stream_mode):
            seen.append(value)
            return iter(())
    monkeypatch.setattr(runtime, 'build_agent', lambda *a, **kw: Agent())
    answer, _, checkpoint = runtime.run_agent(mode='task', tools=[], checkpoint_thread='plan:one',
        user_text='original request', on_token=lambda *_: None, should_stop=lambda: False,
        model=object(), saver=object(), prompt='test', resume_checkpoint=True)
    assert seen == [None] and answer == 'done' and checkpoint == 'saved'


def test_cursor_rejects_tampering_and_other_scope(monkeypatch):
    from finance_multiagent.events import cursor
    monkeypatch.setenv('FMA_EVENT_CURSOR_KEY', 'isolated-test-secret')
    encoded = cursor.encode('plan', 'one', 'workspace', 'user', 7)
    assert cursor.decode(encoded, 'plan', 'one', 'workspace', 'user') == 7
    for token, owner in [(encoded, 'another-user'), (encoded + 'x', 'user')]:
        with pytest.raises(DomainError):
            cursor.decode(token, 'plan', 'one', 'workspace', owner)
