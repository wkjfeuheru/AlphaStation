from types import SimpleNamespace

import pytest


def test_unregistered_outbox_topic_is_not_acknowledged_as_delivered():
    from finance_multiagent.infrastructure.events.outbox import _handle
    with pytest.raises(ValueError, match="unregistered"):
        _handle(None, SimpleNamespace(topic="unknown.capability", payload={}))
