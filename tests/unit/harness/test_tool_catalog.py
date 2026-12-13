import pytest

from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.shared.errors import DomainError


def make_catalog(source):
    from finance_multiagent.harness.tools import catalog as tool_catalog
    assert hasattr(tool_catalog, "ToolCatalog"), "dynamic tool catalog is missing"
    return tool_catalog.ToolCatalog(source)


def spec(name, schema=None):
    return ToolCall(name, name, schema or {"type": "object", "properties": {}}, lambda args: args)


def test_only_core_and_discovery_are_visible_before_loading():
    catalog = make_catalog(lambda: [spec(n) for n in ("read", "write", "edit", "bash", "data::quote")])
    assert {x.name for x in catalog.visible({})} == {"read", "write", "edit", "bash"}
    loaded = catalog.load("data::quote")
    state = {"loaded_tools": {loaded["name"]: loaded["fingerprint"]}}
    assert catalog.resolve(loaded["name"], state).invoke({"x": 2}) == {"x": 2}
    with pytest.raises(DomainError):
        catalog.resolve(loaded["name"], {})


def test_preload_respects_revocation_contract_changes_and_load_receipts():
    import asyncio
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    source = [spec('quote'), spec('denied')]
    receipts = []
    catalog = DynamicTools(lambda: source, preload_tools=('quote','denied','unknown'), on_load=receipts.append)
    ctx = SimpleNamespace(run=SimpleNamespace(allowed_tools={'quote','denied'}, denied_tools={'denied'}))
    state = {'capability_state':{}}
    delta = asyncio.run(catalog.before_model(state, ctx))
    assert set(delta['loaded_tools']) == {'quote'} and receipts == ['quote']
    state['capability_state']['tool_catalog'] = delta
    asyncio.run(catalog.before_model(state, ctx))
    assert receipts == ['quote']
    source[0] = spec('quote', {'type':'object','required':['symbol']})
    updated = asyncio.run(catalog.before_model(state, ctx))
    assert updated != delta and receipts == ['quote','quote']
    source.clear()
    state['capability_state']['tool_catalog'] = updated
    assert asyncio.run(catalog.before_model(state, ctx))['loaded_tools'] == {}
    assert catalog.visible() == []


def test_loaded_tool_is_rejected_after_revocation_or_schema_change():
    tools = [spec("data::quote")]
    catalog = make_catalog(lambda: tools)
    loaded = catalog.load("data::quote")
    state = {"loaded_tools": {loaded["name"]: loaded["fingerprint"]}}
    tools[0] = spec("data::quote", {"type": "object", "required": ["symbol"]})
    with pytest.raises(DomainError):
        catalog.resolve(loaded["name"], state)
    tools.clear()
    assert catalog.visible(state) == []


def test_model_tool_name_collisions_fail_closed():
    catalog = make_catalog(lambda: [spec("data::quote"), spec("data__quote")])
    with pytest.raises(DomainError):
        catalog.load("data::quote")


def test_loaded_output_contract_is_visible_and_changes_revoke_old_grant():
    from dataclasses import replace
    from finance_multiagent.harness.tools.registry import ToolSpec
    trusted = ToolSpec('ratio', 'Returns {value:number|null}; example: {value:0.25}.', {}, lambda _: None,
                       output_schema={'type': 'object', 'properties': {'value': {'type': ['number', 'null']}}})
    tools = [ToolCall(trusted.name, trusted.description, trusted.schema, trusted.handler, trusted_spec=trusted)]
    catalog = make_catalog(lambda: tools)
    loaded = catalog.load('ratio')
    assert loaded['description'] == trusted.description
    assert loaded['output_schema'] == trusted.output_schema
    assert 'output_schema' not in trusted.definition()
    changed = replace(trusted, output_schema={'type': 'string'})
    tools[0] = ToolCall(changed.name, changed.description, changed.schema, changed.handler, trusted_spec=changed)
    with pytest.raises(DomainError):
        catalog.resolve('ratio', {'loaded_tools': {'ratio': loaded['fingerprint']}})


def test_search_matches_terms_and_fallback_does_not_expose_ineligible_tools():
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    source = [ToolCall('snapshot_read', 'Read frozen financials market prices', {}, lambda _: None),
              ToolCall('private', 'market secret', {}, lambda _: None)]
    catalog = DynamicTools(lambda: source, eligible=lambda t: t.name != 'private')
    ctx = SimpleNamespace(run=SimpleNamespace(allowed_tools={'execute_code', 'snapshot_read'}, denied_tools=set()))
    assert [x['name'] for x in catalog.search({'query': 'snapshot market cap'}, ctx).content] == ['snapshot_read']
    fallback = catalog.search({'query': '找一个财务工具'}, ctx).content
    assert [x['name'] for x in fallback] == ['snapshot_read']
    assert fallback[0]['match_kind'] == 'catalog_fallback'


def test_search_loads_bounded_matches_and_exact_name_without_duplicate_receipts():
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    source = [spec(name) for name in ("quote_a", "quote_b", "quote_c", "quote_d", "quote_denied", "quote_other")]
    ctx = SimpleNamespace(run=SimpleNamespace(
        allowed_tools={t.name for t in source[:-1]}, denied_tools={"quote_denied"}))
    receipts = []
    catalog = DynamicTools(lambda: source, on_load=receipts.append)
    for query in ("", "unknown"):
        result = catalog.search({"query": query}, ctx)
        assert not any(row["loaded"] for row in result.content)
        assert not receipts
    result = catalog.search({"query": "quote"}, ctx)
    assert [row["name"] for row in result.content] == ["quote_a", "quote_b", "quote_c", "quote_d"]
    assert receipts == ["quote_a", "quote_b", "quote_c"]
    assert list(result.state_delta["tool_catalog"]["loaded_tools"]) == receipts
    catalog.search({"query": "quote"}, ctx)
    assert len(receipts) == 3
    catalog.search({"query": "quote_d"}, ctx)
    assert receipts[-1] == "quote_d"
    assert len(receipts) == 4


def test_search_by_name_loads_only_exact_tool_and_keeps_grants_on_restore():
    import asyncio
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    source = [spec("data::quote"), spec("data::quote_history")]
    ctx = SimpleNamespace(run=SimpleNamespace(allowed_tools={"data__quote", "data__quote_history"}, denied_tools=set()))
    receipts = []
    catalog = DynamicTools(lambda: source, on_load=receipts.append)
    result = catalog.search({"query": "data__quote"}, ctx)
    assert receipts == ["data::quote"]
    restored = DynamicTools(lambda: source, on_load=receipts.append)
    asyncio.run(restored.before_model({"capability_state": result.state_delta}, ctx))
    assert [t.name for t in restored.visible()] == ["data__quote"]
    source[0] = spec("data::quote", {"type": "object", "required": ["symbol"]})
    assert restored.visible() == []
    restored.search({"query": "data::quote"}, ctx)
    assert receipts == ["data::quote", "data::quote"]


def test_search_skips_changed_and_revoked_contracts_before_publishing_grants():
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    ctx = SimpleNamespace(run=SimpleNamespace(allowed_tools={"quote"}, denied_tools=set()))
    initial = spec("quote")
    for current in ([], [spec("quote", {"type": "object", "required": ["symbol"]})]):
        snapshots = iter([[initial], current])
        receipts = []
        catalog = DynamicTools(lambda: next(snapshots), on_load=receipts.append)
        result = catalog.search({"query": "quote"}, ctx)
        assert not result.content and not result.state_delta
        assert not receipts and not catalog.loaded


def test_search_rejects_denied_load_receipt_and_preserves_roles_and_output_contract():
    from types import SimpleNamespace
    from finance_multiagent.harness.tools.catalog import DynamicTools
    from finance_multiagent.harness.tools.registry import ToolSpec
    trusted = ToolSpec("quote", "market", {}, lambda _: None,
                       caller_modes=frozenset({"direct", "ptc"}), output_schema={"type": "number"})
    tool = ToolCall(trusted.name, trusted.description, trusted.schema, trusted.handler, trusted_spec=trusted)
    role = {"kind": "role", "role_id": "market_analyst"}
    search = ToolCall("tool_search", "search", {}, lambda _: [role])
    ctx = SimpleNamespace(run=SimpleNamespace(
        allowed_tools={"quote", "market_private", "execute_code"}, denied_tools={"execute_code"}))
    def receipt(name):
        return {"error": "permission_denied"} if name == "market_private" else {}
    catalog = DynamicTools(lambda: [tool, spec("market_private"), search], on_load=receipt)
    result = catalog.search({"query": "market"}, ctx)
    row, actual_role = result.content
    assert actual_role == role
    assert row["name"] == "quote" and row["loaded"] and not row["ptc_available"]
    assert row["output_schema"] == trusted.output_schema and "schema" not in row
    assert set(catalog.loaded) == {"quote"}


def test_agent_loads_native_tool_then_executes_it_and_checkpoints_grant():
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.harness.core.messages import AIMessage
    from support.native_fixtures import ScriptedModel, MemoryCheckpoints
    model = ScriptedModel(responses=[
        AIMessage(tool_calls=[{"name": "tool_search", "args": {"query": "data::quote"}, "id": "load"}]),
        AIMessage(tool_calls=[{"name": "data__quote", "args": {}, "id": "quote"}]),
        AIMessage(content="done")])
    tool = ToolCall("data::quote", "quote", {"type": "object", "properties": {}}, lambda _: "price=12")
    store = MemoryCheckpoints()
    result = run_agent(mode="turn", model=model, tools=[tool], saver=store, checkpoint_thread="catalog",
                       user_text="quote", on_token=lambda *_: None, should_stop=lambda: False)
    state = store.rows["catalog"]
    assert result[0] == "done"
    assert "data__quote" not in model.seen[0]
    assert "data__quote" in model.seen[1]
    assert all("tool_load" not in names for names in model.seen)
    assert "tool_load" not in model.requests[0].system_prompt
    assert next(t for t in model.requests[1].tools if t["name"] == "data__quote")["parameters"] == tool.schema
    assert any(message["content"] == "price=12" for message in state["messages"])
    assert "data__quote" in state["capability_state"]["tool_catalog"]["loaded_tools"]
