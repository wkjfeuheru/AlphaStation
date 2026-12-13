from finance_multiagent.harness.core.messages import AIMessage
from finance_multiagent.harness.core.messages import HumanMessage
from finance_multiagent.harness.core.messages import SystemMessage
from finance_multiagent.harness.core.messages import ToolMessage
import pytest
from finance_multiagent.application.conversations.context import compact
from finance_multiagent.shared.errors import DomainError


def test_archive_before_summary_and_keep_tool_pairs(tmp_path):
    old = HumanMessage("旧消息" * 7000)
    previous = SystemMessage("先前摘要", name="context_summary")
    current = HumanMessage("查资料")
    ai = AIMessage("", tool_calls=[{"name":"search","args":{},"id":"call1"}])
    tool = ToolMessage("结果", tool_call_id="call1")
    seen = []
    def summarize(transcript):
        assert list(tmp_path.rglob("*.json"))
        seen.append(transcript)
        return "摘要"
    result = compact([previous, old, current, ai, tool], "chat:test", summarize, tmp_path, window=12000)
    assert seen and "先前摘要" not in seen[0]
    assert result[-3:] == [current, ai, tool]
    assert result[0].name == "context_summary"


def test_timeout_fallback_and_protected_input(tmp_path):
    def timeout(_):
        raise TimeoutError()
    result = compact([HumanMessage("早" * 21000), HumanMessage("保留")], "chat:test", timeout, tmp_path, window=12000)
    assert "context_truncated" in result[0].content
    with pytest.raises(DomainError) as error:
        compact([HumanMessage("保" * 21000)], "chat:other", timeout, tmp_path, window=12000)
    assert error.value.code == "context_overflow"
