from finance_multiagent.harness.core.messages import HumanMessage
from finance_multiagent.harness.capabilities.context.history import compact


def test_archive_is_written_before_summarization_and_failures_propagate():
    import pytest
    calls = []
    messages = [HumanMessage('old' * 15000), HumanMessage('current')]

    def archive(key, raw):
        calls.append(('archive', key))
        raise OSError('archive unavailable')

    with pytest.raises(OSError, match='archive unavailable'):
        compact(messages, 'thread', lambda raw: calls.append(('summary', raw)), archive,
                window=20000, reserve=4096)
    assert calls == [('archive', 'thread')]
