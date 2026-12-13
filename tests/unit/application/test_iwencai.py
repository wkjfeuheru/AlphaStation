import importlib
from types import SimpleNamespace

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.sources.surface import classify_tool
from finance_multiagent.application.sources.surface import preset_enabled_tools
from finance_multiagent.application.research.workflows import effective_tools
from finance_multiagent.application.research.direct_plan import build_direct_plan
from finance_multiagent.application.research.roles import catalog
from finance_multiagent.application.research.roles import narrow


def test_all_iwencai_domains_are_discoverable_without_keyword_guessing():
    names = ['select_etf', 'query_fund_data', 'query_macro_data', 'query_industry_data', 'search_news']
    views = [classify_tool('iwencai', name) for name in names]
    assert all(view.capabilities for view in views)
    _, spec = build_direct_plan(rationale="query", inputs={"question": "query"})
    assert effective_tools(spec["profile"], spec["tool_grant"], views) == views
    assert preset_enabled_tools('iwencai', ['select_etf', 'delete_everything']) == ['select_etf']


def test_seven_roles_use_confirmed_scope_and_no_retired_tools():
    roles = catalog()
    tools = set(roles['data_researcher'].tools)
    remote = {name for name in tools if name.startswith('iwencai::')}
    assert len(remote) == 25
    assert len([n for n in roles['quantitative_analyst'].tools if n.startswith('iwencai::')]) == 20
    for role in roles.values():
        assert {'read', 'write', 'edit', 'bash'} <= set(role.tools)
        assert not any('financekb' in n or 'fuyao' in n for n in role.tools)
    assert not set(roles['risk'].tools) & remote
    assert not set(roles['reviewer'].tools) & remote
    assert 'review.check' in roles['reviewer'].tools
    with pytest.raises(DomainError):
        narrow(roles['risk'], {'tools': ['iwencai::search_news']})
    assert narrow(roles['data_researcher'], {'tools': ['iwencai::select_etf']})['tools'] == ['iwencai::select_etf']


def adapter():
    return importlib.import_module('finance_multiagent.application.sources.iwencai')


def test_rows_retain_raw_location_and_do_not_guess_dynamic_column_semantics():
    raw = {'_http_status': 200, 'datas': [{'证券代码': '600519', '营业收入[20251231]': 123}], 'code_count': 1}
    result = adapter().normalize_result('iwencai', 'query_finance_data', raw)
    assert result.status == 'ok'
    item, = result.items
    assert item['locator']['json_pointer'] == '/datas/0'
    assert item['normalized_fact'] is None
    assert 'known_at' in item['missing']
    assert item['field_paths']['营业收入[20251231]'] == '/datas/0/营业收入[20251231]'


def test_search_retains_excerpt_and_distinguishes_empty_unknown_and_errors():
    source = adapter()
    item, = source.normalize_result('iwencai', 'search_reports', {'data': [
        {'title': 'Report', 'url': 'https://example.org/report', 'summary': 'Excerpt', 'published_at': '2026-12-01'}
    ]}).items
    assert item['excerpt'] == 'Excerpt'
    assert item['locator']['url'] == 'https://example.org/report'
    assert item['source_version'] is None
    assert source.normalize_result('iwencai', 'query_market_data', {'datas': []}).status == 'empty'
    for raw, code in [({'message': 'unknown'}, 'contract_violation'),
                      ({'_http_status': 401, 'datas': []}, 'permission_denied'),
                      ({'_http_status': 429}, 'rate_limited'),
                      ({'success': False, 'datas': []}, 'upstream_unavailable'),
                      ({'code': 1234, 'datas': []}, 'upstream_unavailable')]:
        with pytest.raises(DomainError) as error:
            source.normalize_result('iwencai', 'query_market_data', raw)
        assert error.value.code == code


def test_retired_sources_cannot_be_called_even_with_old_enabled_configuration():
    from finance_multiagent.application.sources.service import SourceService
    registry = SourceService()
    registry._connector = lambda *_: SimpleNamespace(name='fuyao', enabled=True, enabled_tools=['get_quote'])
    with pytest.raises(DomainError) as error:
        registry.call(None, connector_name='fuyao', original_name='get_quote', params={},
                      workspace_id=None, turn_id=None, plan_id=None, task_run_id=None, agent='leader')
    assert error.value.code == 'capability_unavailable'


def test_bridge_error_contract_never_echoes_upstream_messages():
    from finance_multiagent.infrastructure.mcp.iwencai import IwencaiMcpClient
    with IwencaiMcpClient('http://fixture.invalid/mcp') as client:
        error = client.tool_error({'structuredContent': {'gateway_error': {
            'code': 'rate_limited', 'retryable': True, 'retry_after': 2, 'message': 'secret',
        }}})
        assert error.code == 'rate_limited' and error.retryable
        assert error.details['retry_after'] == 2 and 'secret' not in error.message


def test_schema_drift_is_rejected_before_call_and_bad_discovery_marks_down(monkeypatch):
    from finance_multiagent.application.sources import service as module
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def list_tools(self): return [{'name': 'query_market_data', 'inputSchema': {'type': 'object'}}]
        def call_tool(self, *args): pytest.fail('unreviewed schema must not reach upstream')
    monkeypatch.setattr(module, '_client', lambda _: Client())
    connector = SimpleNamespace(name='iwencai', status='ok', transport='streamable_http',
        discovered_tools=[{'name': 'query_market_data', 'input_schema': {'type': 'object', 'required': ['query']}}])
    registry = module.SourceService()
    with pytest.raises(DomainError) as error:
        registry._upstream(connector, 'query_market_data', {'query': 'sample'})
    assert error.value.code == 'contract_violation'
    with pytest.raises(DomainError):
        registry.handshake(None, connector, commit=False)
    assert connector.status == 'down'


def test_direct_root_allows_each_iwencai_capability():
    from finance_multiagent.application.research.direct_plan import build_direct_plan
    _, root = build_direct_plan(rationale='simple query', inputs={'question': '查询宏观数据'})
    for tool in adapter().TOOLS:
        assert set(classify_tool('iwencai', tool).capabilities) <= set(root['tool_grant']['capabilities'])
