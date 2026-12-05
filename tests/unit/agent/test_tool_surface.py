from finance_multiagent.core.domain import DomainError
from finance_multiagent.data.surface import (
    classify_tool,
    direct_research_surface,
    preset_enabled_tools,
    turn_surface,
)
import pytest


def test_fuyao_names_stay_original_and_snapshots_are_not_historical():
    market = classify_tool("fuyao", "get_realtime_quote")
    financial = classify_tool("fuyao", "get_financial_statement")
    assert market.qualified_name == "fuyao::get_realtime_quote"
    assert market.capabilities == ("data.market",)
    assert market.pit_quality == "snapshot_only"
    assert financial.capabilities == ("data.financial",)
    assert financial.pit_quality == "snapshot_only"


def test_builtin_preset_excludes_fuyao_news_and_financekb_quotes():
    fuyao = preset_enabled_tools("fuyao", ["get_realtime_quote", "news", "hk-share", "get_balance_sheet"])
    knowledge = preset_enabled_tools("financekb", ["kb.search", "kb.get_chunk", "get_kline", "quote_latest"])
    assert fuyao == ["get_realtime_quote", "get_balance_sheet"]
    assert knowledge == ["kb.search", "kb.get_chunk"]


def test_turn_surface_has_plan_create_and_no_market_tools():
    names = [item.qualified_name for item in turn_surface()]
    assert names[:2] == ["plan.create", "skill.discover"]
    assert "memory.read" in names and "files.read" in names
    assert all(not name.startswith("fuyao::") for name in names)


def test_direct_task_receives_only_granted_enabled_tools():
    listed = [
        classify_tool("fuyao", "get_realtime_quote"),
        classify_tool("fuyao", "news"),
        classify_tool("financekb", "kb.search"),
    ]
    enabled = {"fuyao": ["get_realtime_quote"], "financekb": ["kb.search"]}
    surface = direct_research_surface(listed, enabled)
    assert [item.qualified_name for item in surface] == [
        "financekb::kb.search", "fuyao::get_realtime_quote",
    ]


def test_disabling_a_tool_removes_it_from_the_next_research_surface():
    listed = [classify_tool("fuyao", "get_realtime_quote")]
    assert direct_research_surface(listed, {"fuyao": []}) == []


def test_disabled_connector_is_not_callable():
    tool = classify_tool("fuyao", "get_realtime_quote")
    with pytest.raises(DomainError) as caught:
        tool.ensure_callable(connector_enabled=False, enabled_tools=["get_realtime_quote"])
    assert caught.value.code == "upstream_unavailable"


def test_tool_omitted_from_enabled_list_is_unknown():
    tool = classify_tool("fuyao", "get_realtime_quote")
    with pytest.raises(DomainError) as caught:
        tool.ensure_callable(connector_enabled=True, enabled_tools=["get_balance_sheet"])
    assert caught.value.code == "unknown_tool"
def test_mcp_tool_preserves_nullable_filter_objects():
    from finance_multiagent.agent.runtime import ToolCall, langchain_tools

    schema = {"type": "object", "properties": {"filters": {"anyOf": [
        {"type": "object", "properties": {"broker": {"type": "array", "items": {"type": "string"}}}},
        {"type": "null"},
    ]}}}
    tool, = langchain_tools([ToolCall("research", "检索", schema, lambda params: params)])
    args = {"filters": {"broker": ["研究所"]}}
    assert tool.invoke(args) == args
    assert tool.invoke({}) == {}

