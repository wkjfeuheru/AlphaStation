"""Real HTTP MCP transport against a local synthetic OpenAPI, never live Iwencai."""
import json
import os
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep
from uuid import uuid4

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(os.getenv('FMA_IWENCAI_HTTP_TEST') != '1', reason='isolated MCP and fixture HTTP required')


def test_25_tools_transport_gateway_evidence_and_permissions(factory, planned, monkeypatch):
    from finance_multiagent.application.workspaces.knowledge_requests import Policy
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.sources.iwencai import TOOLS
    from finance_multiagent.application.sources.service import SourceService
    from finance_multiagent.infrastructure.persistence.models.models import Connector
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.infrastructure.storage.objects import object_store

    storage = object_store()
    if not storage.bucket_exists(bucket_name()):
        storage.make_bucket(bucket_name())

    class Handler(BaseHTTPRequestHandler):
        status = 200
        calls = []

        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.calls.append((self.path, body))
            assert self.headers['Authorization'] == 'Bearer synthetic-only'
            data = {'data': [{'title': 'Test report', 'summary': 'Synthetic excerpt',
                             'fulltext': 'not authorized to retain', 'url': 'https://fixture.invalid/report'}]} if 'search' in self.path else {
                'datas': [{'symbol': 'TEST', 'metric': 'revenue', 'period': '2025-12-31',
                           'value': '12.50', 'unit': '亿元', 'currency': 'CNY'}]}
            self.send_response(self.status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    server = ThreadingHTTPServer(('0.0.0.0', 18889), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    monkeypatch.setenv('FMA_S5_DATA_ENABLED', '1')
    registry = SourceService()
    original = None
    connector_id = None
    try:
        with factory() as s:
            workspace = s.get(Plan, planned).workspace_id
            connector = s.scalar(select(Connector).where(Connector.name == 'iwencai'))
            if connector:
                original = {key: getattr(connector, key) for key in ('endpoint','auth_ref','enabled','enabled_tools','discovered_tools','capabilities','status','headers_json')}
            else:
                connector = Connector(id=uuid4(), name='iwencai', display_name='fixture', kind='mcp',
                                      transport='streamable_http', created_by='test', created_at=now(), updated_at=now())
                s.add(connector)
            connector.endpoint = os.environ['FMA_IWENCAI_MCP_URL']
            connector.auth_ref = 'env:FMA_IWENCAI_MCP_TOKEN'
            connector.headers_json = {'auth_type':'bearer'}
            connector.is_builtin = True; connector.enabled = True
            connector.discovered_tools = []; connector.enabled_tools = []
            s.flush(); connector_id = connector.id
            assert registry.handshake(s, connector)['tools_discovered'] == 25

            def call(name):
                return registry.call(s, connector_name='iwencai', original_name=name, params={'query':'synthetic example'},
                    workspace_id=workspace, turn_id=None, plan_id=planned, task_run_id=None, agent='leader')

            with pytest.raises(DomainError, match='授权'):
                call('query_market_data')
            assert Handler.calls == []
            for name in TOOLS:
                policy = Policy(source='iwencai', tool=name, schema_hash=evidence.schema_hash(connector, name),
                    expected_version=0, basis='ISOLATED SYNTHETIC FIXTURE ONLY', valid_until=now()+timedelta(days=1),
                    read=True, retention='excerpt' if name.startswith('search_') else 'response', retention_days=1)
                evidence.register(s, workspace, connector, name, policy)
            s.commit()
            for name in TOOLS:
                sleep(3.1)  # Respect the actual 20 requests/minute gateway quota.
                result = call(name)
                assert result['status'] == 'ok'
                assert len(result['evidence_ids']) == 1
                item = s.get(EvidenceItem, decode_id('ev', result['evidence_ids'][0]))
                detail = evidence.read_item(s, item)
                assert detail['locator']['json_pointer'].endswith('/0')
                if name.startswith('search_'):
                    assert detail['excerpt'] == 'Synthetic excerpt'
                    assert 'not authorized' not in json.dumps(result)
                else:
                    assert detail['value']['value'] == '12.50'
                    assert detail['normalized_fact']['value'] == '1250000000.00'
                assert evidence.access_state(s, item.provenance_id, 'export') == 'restricted'
            assert len(Handler.calls) == 25
            for status, code in [(401,'permission_denied'),(402,'quota_exceeded'),(429,'rate_limited'),(500,'upstream_unavailable')]:
                sleep(3.1)
                Handler.status = status
                with pytest.raises(DomainError) as error:
                    call('query_market_data')
                assert error.value.code == code
            Handler.status = 200
            connector.enabled = False; s.commit()
            before = len(Handler.calls)
            with pytest.raises(DomainError):
                call('query_market_data')
            assert len(Handler.calls) == before
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
        if connector_id:
            with factory() as s:
                connector = s.get(Connector, connector_id)
                if original:
                    for key, value in original.items(): setattr(connector, key, value)
                elif connector:
                    s.delete(connector)
                s.commit()
