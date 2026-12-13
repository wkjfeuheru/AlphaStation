from finance_multiagent.application.sources.iwencai import TOOLS


def test_only_explicit_reviewed_tools_receive_ptc(monkeypatch):
    from finance_multiagent.application.sources.contracts import source_spec, approved_tools
    monkeypatch.delenv('FMA_S4_READ_TOOLS', raising=False)
    assert len(approved_tools()) == 25
    for name in TOOLS:
        spec = source_spec('iwencai::' + name, 'query', {}, lambda args: args)
        assert spec.read_only and spec.caller_modes == frozenset({'direct', 'ptc'})
    for name in ('iwencai::new_query', 'custom::query_finance_data'):
        assert source_spec(name, 'query', {}, lambda args: args).caller_modes == frozenset({'direct'})
    monkeypatch.setenv('FMA_S4_READ_TOOLS', 'iwencai::query_finance_data,custom::query_finance_data')
    assert approved_tools() == {'iwencai::query_finance_data'}
    assert 'ptc' not in source_spec('iwencai::query_market_data', '', {}, lambda a: a).caller_modes


def test_adapter_preserves_source_policy_and_catalog_exposes_it(monkeypatch):
    from finance_multiagent.application.sources.contracts import source_tool
    from finance_multiagent.harness.tools.catalog import ToolCatalog
    monkeypatch.delenv('FMA_S4_READ_TOOLS', raising=False)
    tool = source_tool('iwencai::query_finance_data', 'query', {'type': 'object'}, lambda a: a)
    loaded = ToolCatalog(lambda: [tool]).load('iwencai__query_finance_data')
    assert loaded['caller_modes'] == ['direct', 'ptc']
    assert tool.trusted_spec.read_only


def test_discovery_narrows_ptc_for_profile_no_code_and_approval():
    from types import SimpleNamespace
    from finance_multiagent.application.compat.profiles import from_legacy
    from finance_multiagent.application.research.agent_tools import ptc_enabled
    from finance_multiagent.application.sources.contracts import source_tool
    name='iwencai::query_finance_data'
    plan=SimpleNamespace(root_spec={'harness_profile':from_legacy('hybrid').to_dict(),
                                   'tool_grant':{'deny':[],'ask':[]}},orchestration={'constraints':{}})
    assert ptc_enabled(plan,name) and ptc_enabled(plan,name,child=True)
    for restriction in ('ask','deny'):
        plan.root_spec['tool_grant'][restriction]=['iwencai::*']
        assert not ptc_enabled(plan,name) and not ptc_enabled(plan,name,child=True)
        plan.root_spec['tool_grant'][restriction]=[]
    plan.orchestration['constraints']['no_code']=True
    assert not ptc_enabled(plan,name)
    tool=source_tool(name,'query',{},lambda args:args,ptc_enabled=ptc_enabled(plan,name))
    assert tool.trusted_spec.caller_modes==frozenset({'direct'})
    plan.orchestration['constraints']['no_code']=False
    plan.root_spec['harness_profile']=from_legacy('ptc').to_dict()
    assert ptc_enabled(plan,name) and not ptc_enabled(plan,name,child=True)


def test_runtime_grants_recheck_declared_tool_task_and_source(monkeypatch):
    import pytest
    from types import SimpleNamespace
    from finance_multiagent.application.research import programs,agent_tools
    from finance_multiagent.shared.errors import DomainError
    name='iwencai::query_finance_data'
    connector=SimpleNamespace(id='source',transport='streamable_http',endpoint='http://fixture.invalid/mcp',
                              auth_ref=None,headers_json={})
    session=SimpleNamespace(scalar=lambda _:connector)
    plan=SimpleNamespace(root_spec={'tool_grant':{'deny':[],'ask':[]}},orchestration={'constraints':{}})
    remote={name:(SimpleNamespace(server_id='iwencai'),{'input_schema':{'type':'object'}})}
    monkeypatch.setattr(agent_tools,'remote_tools',lambda *_:remote)
    monkeypatch.delenv('FMA_S4_READ_TOOLS',raising=False)
    program=SimpleNamespace(tools=[name])
    assert name in programs.grants(session,plan,program,{'javascript':'image'})
    for rule,error in [('ask','approval_requires_direct'),('deny','permission_denied')]:
        plan.root_spec['tool_grant'][rule]=['iwencai::*']
        with pytest.raises(DomainError) as caught:programs.grants(session,plan,program,{'javascript':'image'})
        assert caught.value.code==error
        plan.root_spec['tool_grant'][rule]=[]
    plan.orchestration['constraints']['no_code']=True
    with pytest.raises(DomainError):programs.grants(session,plan,program,{'javascript':'image'})
    plan.orchestration['constraints']['no_code']=False
    connector.transport='internal'
    with pytest.raises(DomainError):programs.grants(session,plan,program,{'javascript':'image'})
    connector.transport='streamable_http'
    remote.clear()  # Revoked source policy/connector disappears from the live surface.
    with pytest.raises(DomainError):programs.grants(session,plan,program,{'javascript':'image'})


def test_custom_names_and_remote_annotations_do_not_declare_research_rights():
    from types import SimpleNamespace
    from finance_multiagent.application.sources.surface import classify_tool
    from finance_multiagent.application.research.workflows import effective_tools

    unreviewed = classify_tool("external", "query_market_price")
    assert not unreviewed.capabilities and not unreviewed.read_only
    policy = SimpleNamespace(use={"schema_hash": "schema", "connector_hash": "connector",
        "tool_contract": {"capabilities": ["data.market"], "read_only": True, "caller_modes": ["direct"]}})
    reviewed = classify_tool("external", "last_update_time", policy=policy)
    assert effective_tools("leader", None, [unreviewed, reviewed]) == [reviewed]
    assert not effective_tools("financial_analyst", None, [reviewed])


def test_custom_contract_rejects_invalid_or_escalated_declarations():
    import pytest
    from pydantic import ValidationError
    from finance_multiagent.application.sources.surface import CustomToolContract

    base = {"capabilities": ["data.market"], "read_only": True, "caller_modes": ["direct"]}
    for replacement in ({"capabilities": []}, {"capabilities": ["files"]}, {"caller_modes": ["ptc"]},
                        {"read_only": "true"}, {"caller_modes": []}, {"extra": True}):
        with pytest.raises(ValidationError):
            CustomToolContract.model_validate({**base, **replacement})


def test_custom_upstream_schema_drift_is_denied_before_call():
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    import pytest
    from finance_multiagent.application.sources.service import SourceService
    from finance_multiagent.shared.errors import DomainError

    connector = SimpleNamespace(name="external", discovered_tools=[{"name":"lookup","input_schema":{"type":"object"}}])
    client = Mock()
    service = SourceService(client_factory=lambda _: nullcontext(client))
    advertised = {"name":"lookup", "inputSchema":{"type":"object"}, "annotations":{"readOnlyHint":True}}
    for tools in ([], [advertised, advertised], [{**advertised, "inputSchema":{"type":"string"}}]):
        client.list_tools.return_value = tools
        with pytest.raises(DomainError) as exc:
            service._upstream(connector, "lookup", {})
        assert exc.value.code == "contract_violation"
    client.call_tool.assert_not_called()
    client.list_tools.return_value = [advertised]
    service._upstream(connector, "lookup", {})
    client.call_tool.assert_called_once_with("lookup", {})
