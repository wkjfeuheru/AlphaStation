import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects.postgresql import JSONB

from finance_multiagent.application.sources import service as registry
from finance_multiagent.infrastructure.mcp.client import McpClient
from finance_multiagent.application.sources.normalize import normalize_invocation
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.sources import connectors
from finance_multiagent.infrastructure.storage import artifact_bytes as artifact_content


def connector(**overrides):
    return SimpleNamespace(**{
        "id": uuid4(), "endpoint": "https://fixture.test/mcp", "enabled": True,
        "name": "custom", "transport": "streamable_http", "enabled_tools": ["lookup"],
        "discovered_tools": [{"name": "lookup"}], "headers_json": {}, "auth_ref": None,
        "updated_at": datetime.now(timezone.utc), "is_builtin": False, **overrides,
    })


def invocation(raw, **overrides):
    return normalize_invocation(**{
        "server_id": "custom", "original_name": "lookup", "params": {},
        "raw": raw, "endpoint": "https://fixture.test/mcp", **overrides,
    })


def test_custom_pit_matches_nullable_database_contract():
    assert invocation({"value": 7})["pit_quality"] is None
    assert invocation({"value": 7}, server_id="fuyao")["pit_quality"] == "snapshot_only"


def test_cache_retains_original_fetch_time_and_separates_configs(monkeypatch):
    from contextlib import contextmanager
    from finance_multiagent.infrastructure.cache.source_cache import Slot
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    class Cache:
        entries = {}
        @contextmanager
        def acquire(self, workspace, key, **kwargs):
            yield Slot(entry=self.entries.get(key), owner=None if key in self.entries else "owner")
        def store(self, workspace, key, slot, entry):
            self.entries[key] = entry
            return 0
    row = connector(name="iwencai", enabled_tools=["query_finance_data"],
                    discovered_tools=[{"name":"query_finance_data"}])
    client = registry.SourceService(cache=Cache())
    upstream = Mock(side_effect=[{"datas":[{"value": v}]} for v in ("first","second","third")])
    from itertools import count
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.shared.ids import encode_id

    counter = count()
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(registry, "now", lambda: clock + timedelta(seconds=next(counter)))
    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    row.discovered_tools[0]["input_schema"] = {"type":"object"}
    session = Mock()
    session.scalar.return_value = SimpleNamespace(id=uuid4(), source=row.name, tool="query_finance_data", version=1, valid_until=clock+timedelta(days=1),
        use={"retention":"response", "read":True, "retention_days":1, "ttl_seconds":60,
             "schema_hash":evidence.schema_hash(row,"query_finance_data")})
    saved = {}
    def persist(_session, record, _connector, workspace, *_args):
        ident = uuid4()
        saved[ident] = SimpleNamespace(id=ident, workspace_id=workspace, source=row.name, tool=record["tool"],
            raw_result=record["raw_result"], status="ok", cache_hit=False, endpoint=record["endpoint"],
            fetched_at=datetime.fromisoformat(record["fetched_at"]), result_hash=record["result_hash"])
        return encode_id("prv",ident), None
    access = SimpleNamespace(policy_id=session.scalar.return_value.id, expires_at=clock+timedelta(days=1))
    session.get.side_effect = lambda model, ident, **kw: access if model is ProvenanceAccess else saved[ident]
    monkeypatch.setattr(registry, "_insert_provenance", persist)
    monkeypatch.setattr(registry, "read_provenance_result", lambda _session, receipt: receipt.raw_result)
    monkeypatch.setattr(evidence, "require_access", lambda *args: None)
    monkeypatch.setattr(client, "_connector", lambda *_: row)
    monkeypatch.setattr(registry.pressure, "admit", Mock())
    monkeypatch.setattr(registry.pressure, "settle", Mock())
    monkeypatch.setattr(client, "_upstream", upstream)
    params = dict(connector_name=row.name, original_name="query_finance_data", params={},
                  workspace_id=uuid4(), turn_id=None, plan_id=None, task_run_id=None, agent="leader")
    first = client.call(session, **params)
    second = client.call(session, **params)
    assert second["cache_hit"] and second["fetched_at"] == first["fetched_at"]
    row.updated_at += timedelta(seconds=1)
    amended = client.call(session, **params)
    assert not amended["cache_hit"] and amended["raw_result"] == {"datas":[{"value": "second"}]}
    row.endpoint = "https://other.test/mcp"
    moved = client.call(session, **params)
    assert not moved["cache_hit"] and moved["raw_result"] == {"datas":[{"value": "third"}]}
    assert moved["endpoint"] == row.endpoint


def test_invalid_credential_update_preserves_prior_secret(monkeypatch):
    row = connector(auth_ref="sec:existing")
    session = Mock()
    session.scalar.return_value = row
    monkeypatch.setattr(connectors, "current_user", lambda _: object())
    monkeypatch.setattr(connectors, "record", Mock())
    vault = {"sec:existing": "old"}
    monkeypatch.setattr(connectors, "save_secret", lambda value: vault.update({"sec:new": value}) or "sec:new")
    monkeypatch.setattr(connectors, "delete_secret", lambda ref: vault.pop(ref))
    with pytest.raises(DomainError):
        connectors.patch_connector(session, row.name,
                                   {"auth": {"type": "bearer", "token": "new"},
                                    "enabled_tools": ["unregistered"]}, "test")
    assert vault == {"sec:existing": "old"}
    assert row.auth_ref == "sec:existing"


def test_rotation_retires_old_only_after_commit(monkeypatch):
    row = connector(auth_ref="sec:existing")
    session = Mock()
    session.scalar.return_value = row
    monkeypatch.setattr(connectors, "current_user", lambda _: object())
    monkeypatch.setattr(connectors, "record", Mock())
    monkeypatch.setattr(connectors, "connector_body", lambda r: r)
    monkeypatch.setattr(connectors, "save_secret", lambda _: "sec:new")

    def retire(ref):
        assert ref == "sec:existing"
        session.commit.assert_called_once()
        assert row.auth_ref == "sec:new"

    monkeypatch.setattr(connectors, "delete_secret", retire)
    connectors.patch_connector(session, row.name, {"auth": {"type": "bearer", "token": "new"}}, "test")


@pytest.mark.parametrize("phase", ["flush", "commit"])
def test_failed_rotation_never_retires_last_confirmed_secret(monkeypatch, phase):
    row = connector(auth_ref="sec:existing")
    session = Mock()
    session.scalar.return_value = row
    getattr(session, phase).side_effect = RuntimeError("database unavailable")
    monkeypatch.setattr(connectors, "current_user", lambda _: object())
    monkeypatch.setattr(connectors, "record", Mock())
    monkeypatch.setattr(connectors, "save_secret", lambda _: "sec:new")
    retire = Mock()
    monkeypatch.setattr(connectors, "delete_secret", retire)
    with pytest.raises(RuntimeError, match="database unavailable"):
        connectors.patch_connector(session, row.name, {"auth": {"type": "bearer", "token": "new"}}, "test")
    if phase == "flush":
        retire.assert_called_once_with("sec:new")
    else:
        retire.assert_not_called()


def test_large_result_uses_authorized_artifact_ref_and_verifies_hash(monkeypatch):
    session = Mock()
    workspace = uuid4()
    raw = {"data": {"item": [{"ticker": "600519", "note": "甲" * 100_000, "last_price": 25}]}}
    record = invocation(raw, server_id="fuyao")
    objects = {}

    def put(bucket, key, stream, size, content_type):
        objects[(bucket, key)] = blob = stream.read()
        assert size == len(blob) and content_type == "application/json"

    def get(bucket, key):
        response = Mock()
        response.read.return_value = objects[(bucket, key)]
        return response

    store = SimpleNamespace(put_object=put, get_object=get)
    for module in (registry, artifact_content):
        monkeypatch.setattr(module, "object_store", lambda: store)
        monkeypatch.setattr(module, "bucket_name", lambda: "fixture")
    _, ref = registry._insert_provenance(session, record, connector(), workspace, None, None, None, "leader")
    artifact, provenance = [call.args[0] for call in session.add.call_args_list]
    session.get.return_value = artifact
    assert artifact.workspace_id == workspace and provenance.raw_result is None
    assert type(type(provenance).__table__.c.raw_result.type) is JSONB
    assert type(provenance).__table__.c.raw_result.type.none_as_null
    assert provenance.result_artifact_ref == ref
    key, = objects.keys()
    assert hashlib.sha256(objects[key]).hexdigest() == provenance.result_hash
    assert registry.read_provenance_result(session, provenance) == raw
    objects[key] = b"{}"
    with pytest.raises(DomainError):
        registry.read_provenance_result(session, provenance)


def test_tools_list_error_keeps_registry_authorizations(monkeypatch):
    def send(request):
        msg = json.loads(request.content)
        if msg["method"] == "notifications/initialized":
            return httpx.Response(202)
        if msg["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {"serverInfo": {}}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603}})

    client = McpClient("https://fixture.test/mcp")
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(send))
    monkeypatch.setattr(registry, "_client", lambda _: client)
    row = connector()
    with pytest.raises(DomainError):
        registry.SourceService().handshake(Mock(), row)
    assert row.status == "down"
    assert row.enabled_tools == ["lookup"]
    assert row.discovered_tools == [{"name": "lookup"}]


def test_legacy_sse_uses_both_endpoints_and_business_headers(monkeypatch):
    from queue import Queue

    incoming = Queue()
    requests = []

    class OpenSse(httpx.SyncByteStream):
        def __iter__(self):
            yield b"event: endpoint\ndata: /messages?session=fixture\n\n"
            while True:
                yield incoming.get(timeout=1)

    def send(request):
        requests.append((request.method, request.url.path))
        assert request.headers["authorization"] == "Bearer fixture"
        assert request.headers["x-tenant"] == "research"
        if request.method == "GET":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=OpenSse())
        msg = json.loads(request.content)
        if "id" in msg:
            result = {
                "initialize": {"serverInfo": {}},
                "tools/list": {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]},
                "tools/call": {"structuredContent": {"value": 7}},
            }[msg["method"]]
            split = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}, indent=1).splitlines()
            event = "event: message\n" + "\n".join("data: " + line for line in split) + "\n\n"
            incoming.put(event.encode())
        return httpx.Response(202)

    from finance_multiagent.composition import resources as transport
    monkeypatch.setattr(transport, "read_secret", lambda _: "fixture")
    row = connector(transport="sse", auth_ref="sec:existing", headers_json={"X-Tenant": "research"})
    with registry._client(row) as client:
        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(send))
        assert [tool["name"] for tool in client.list_tools()] == ["lookup"]
        assert client.call_tool("lookup", {}) == {"value": 7}
    assert requests[0] == ("GET", "/mcp")
    assert requests[1:] == [("POST", "/messages")] * 4


def test_streamable_http_sse_reads_matching_result_before_stream_closes():
    class ReplyEvents(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
            yield b'data: {"jsonrpc":"2.0","id":1,"result":{"structuredContent":{"value":7}}}\n\n'
            pytest.fail("client read past its matching response")

    def send(request):
        assert request.method == "POST"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=ReplyEvents())

    with McpClient("https://fixture.test/mcp") as client:
        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(send))
        assert client.call_tool("lookup", {}) == {"value": 7}
