"""Shared chain for offline Docker tests and explicitly enabled live acceptance."""
from datetime import timedelta
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select

TOOL = 'iwencai::query_finance_data'
PROGRAM = '''
const companies = ['600519.SH', '000858.SZ'];
const replies = await Promise.all(companies.map(entity => tools.call('iwencai::query_finance_data',
  {query: entity + ' 2025年和2024年年报合并报表归属于母公司股东的净利润，币种，会计准则', page:'1', limit:'1'}, 'query.'+entity)));
if (replies.some(r => r.status !== 'ok' || !r.provenance_id)) throw new Error('query unavailable');
const refs = replies.map(r => r.provenance_id);
const request = {current_period:'2025', base_period:'2024', window:'annual',
  companies:companies.map((entity,i) => ({entity,input_refs:[refs[i]]}))};
await tools.call('write', {path:'profit-request.json',content:JSON.stringify(request)}, 'request.write');
const run = await tools.call('bash', {command:'python /opt/fma/calculations/profit_comparison.py profit-request.json /input/materials.json profit-comparison.json',input_refs:refs}, 'calculate');
if (run.exit_code !== 0 || run.timed_out) throw new Error(JSON.stringify(run));
const file = await tools.call('read', {path:'profit-comparison.json',limit:24000}, 'result.read');
if (file.truncated) throw new Error('result truncated');
const report=JSON.parse(file.text);
const brief=({entity,growth_rate}) => ({entity,growth_rate});
return {summary:JSON.stringify({status:report.status,comparisons:report.comparisons.map(brief),
  ranking:report.ranking.map(brief),excluded:report.excluded})};
'''
TOOLS = [TOOL, 'write', 'bash', 'read']


@pytest.fixture
def finance_source(factory, planned, monkeypatch):
    from finance_multiagent.application.sources.service import SourceService
    from finance_multiagent.application.research.execution import REGISTRY
    from finance_multiagent.application.workspaces.knowledge_requests import Policy
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.infrastructure.persistence.models.models import Connector, Plan
    from finance_multiagent.shared.clock import now
    from support.profit_data import material
    live = os.getenv('FMA_PROFIT_LIVE') == '1'
    monkeypatch.delenv('FMA_S4_READ_TOOLS', raising=False)
    monkeypatch.setenv('FMA_S5_DATA_ENABLED', '1')
    calls = []
    upstream = REGISTRY._upstream
    barrier = Barrier(2, timeout=15)

    def query(connector, name, arguments):
        calls.append(arguments)
        if live:
            return upstream(connector, name, arguments)
        barrier.wait()  # A serialized implementation cannot pass this fixture.
        entity = arguments['query'].split()[0]
        return material(entity, '120' if entity == '600519.SH' else '150', '100')

    monkeypatch.setattr(REGISTRY, '_upstream', query)
    with factory() as session:
        assert session.scalar(select(Connector).where(Connector.name == 'iwencai')) is None
        connector = Connector(id=uuid4(), name='iwencai', display_name='Profit acceptance', kind='mcp',
            transport='streamable_http', endpoint=os.environ['FMA_IWENCAI_MCP_URL'] if live else 'http://profit.invalid/mcp',
            enabled=True, is_builtin=True, created_by='test', created_at=now(), updated_at=now(),
            headers_json={'auth_type':'bearer'} if live else {},
            auth_ref='env:FMA_IWENCAI_MCP_TOKEN' if live else None,
            discovered_tools=[], enabled_tools=[])
        session.add(connector);session.flush()
        if live:
            assert SourceService().handshake(session, connector)['tools_discovered'] == 25
        else:
            connector.discovered_tools=[{'name':'query_finance_data', 'description':'Synthetic finance fixture',
                'input_schema':{'type':'object','properties':{key:{'type':'string'} for key in ('query','page','limit')},
                                'required':['query']}}]
            connector.enabled_tools=['query_finance_data']
        workspace=session.get(Plan,planned).workspace_id
        evidence.register(session, workspace, connector, 'query_finance_data', Policy(
            source='iwencai',tool='query_finance_data',schema_hash=evidence.schema_hash(connector,'query_finance_data'),
            expected_version=0,basis='User-authorized isolated profit comparison acceptance',
            valid_until=now()+timedelta(days=1),read=True,retention='response',retention_days=1))
        session.commit();ident=connector.id
    try:
        yield calls
    finally:
        with factory() as session:
            session.delete(session.get(Connector,ident));session.commit()


def claim(factory, planned):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.runtime import main_profile
    profile=main_profile().model_copy(update={'ptc':True,'delegate':False,'planning':'off'})
    with factory() as session:
        plan=root.locked(session,planned)
        plan.root_spec={**plan.root_spec,'harness_profile':profile.to_dict()}
        owner=root.claim(session,planned)
        workspace=plan.workspace_id
        session.commit()
    return owner,profile,workspace
