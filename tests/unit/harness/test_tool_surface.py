from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.sources.surface import classify_tool
from finance_multiagent.application.sources.surface import preset_enabled_tools
import pytest


def test_iwencai_names_stay_original_and_historical_quality_is_unknown():
    market = classify_tool("iwencai", "query_market_data")
    assert market.qualified_name == "iwencai::query_market_data"
    assert market.capabilities == ("data.market",)
    assert market.pit_quality == "unknown"


def test_retired_builtin_presets_are_empty():
    assert preset_enabled_tools("fuyao", ["get_realtime_quote", "news"]) == []
    assert preset_enabled_tools("financekb", ["search_research"]) == []
    assert preset_enabled_tools("iwencai", ["query_market_data", "unknown"]) == ["query_market_data"]


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("identified", [False, True])
def test_turn_catalog_is_the_production_assembly(monkeypatch, scheduled, identified):
    from types import SimpleNamespace
    from uuid import uuid4
    from finance_multiagent.application.conversations.runner import turn_tools
    from finance_multiagent.application.workspaces import tool_execution
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.harness.core.contracts import ModelResponse
    from support.native_fixtures import MemoryCheckpoints
    from finance_multiagent.harness.tools.workspace import RESIDENT_TOOL_NAMES

    # Only workspace recovery requires a database. Exercise the real factories and catalog.
    monkeypatch.setattr(tool_execution, "recover_workspace", lambda context: None)
    raw = {"scheduled_run_id": str(uuid4())} if scheduled else {}
    if identified:
        raw["initiator_id"] = str(uuid4())
    turn = SimpleNamespace(id=uuid4(), workspace_id=uuid4(), thread_id=uuid4(), input_json=raw,
                           lease_token=uuid4(), skill_binding=None)
    tools = turn_tools(turn, turn.lease_token, lambda: False, [])
    observed = []

    class Capture:
        def request_size(self, request):
            return 1500

        async def complete(self, request, context):
            observed.append(({t["name"] for t in request.tools}, context.run.allowed_tools))
            return ModelResponse(content="ok")

    # Request all candidates, including retired aliases, through the real runtime filter.
    run_agent(mode="turn", tools=tools, checkpoint_thread=str(turn.id), user_text="目录检查",
              model=Capture(), saver=MemoryCheckpoints(), on_token=lambda *_: None,
              should_stop=lambda: False, preload_tools=[item.name for item in tools])
    expected = {"tool_search", "plan_create", "calculator", "skill_discover", "files_list",
                "files_parse_pdf", *RESIDENT_TOOL_NAMES}
    if not scheduled:
        expected.add("automation_draft")
    if identified:
        expected.add("memory_search")
    assert observed == [(expected, expected)]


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
    from finance_multiagent.harness.tools.registry import ToolSpec, ToolRegistry

    schema = {"type": "object", "properties": {"filters": {"anyOf": [
        {"type": "object", "properties": {"broker": {"type": "array", "items": {"type": "string"}}}},
        {"type": "null"},
    ]}}}
    tool = ToolRegistry([ToolSpec("research", "检索", schema, lambda params, context: params)]).resolve("research")
    args = {"filters": {"broker": ["研究所"]}}
    assert tool.handler(args, None) == args
    assert tool.handler({}, None) == {}

