"""Verify MCP fixes using the isolated deployment's database, Redis, and MinIO.

Feed this script to `python -` in the disposable acceptance project's API
container. Upstream requests use a fixture transport.
"""

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from queue import Queue
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import select

from finance_multiagent.application.delivery.artifact_views import owned_artifact
from finance_multiagent.application.provenance.queries import provenance_body
from finance_multiagent.application.sources import service as registry
from finance_multiagent.infrastructure.storage.secrets import read_secret
from finance_multiagent.infrastructure.persistence.models.models import Connector
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.sources import connectors
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.application.workspaces.service import create_workspace


class FixtureEvents(httpx.SyncByteStream):
    def __init__(self, incoming):
        self.incoming = incoming

    def __iter__(self):
        yield b"event: endpoint\ndata: /messages\n\n"
        while True:
            yield self.incoming.get(timeout=2)


def main():
    slug = "qa-mcp-" + uuid4().hex[:8]
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    broken_discovery = False
    large_result = {"data": {"item": [{"ticker": "600519", "note": "甲" * 80_000, "value": 13}]}}
    calls = []

    def transport(incoming, expected_token):
        def send(request):
            assert request.headers.get("authorization") == f"Bearer {expected_token}"
            assert request.headers.get("x-tenant") == "fixture"
            if request.method == "GET":
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                      stream=FixtureEvents(incoming))
            msg = json.loads(request.content)
            method = msg["method"]
            calls.append((request.url.host, request.url.path, method))
            if "id" not in msg:
                return httpx.Response(202)
            response = {"jsonrpc": "2.0", "id": msg["id"]}
            if method == "initialize":
                response["result"] = {"serverInfo": {"name": "offline-fixture"}}
            elif method == "tools/list" and broken_discovery:
                response["error"] = {"code": -32603, "message": "fixture failure"}
            elif method == "tools/list":
                response["result"] = {
                    "tools": [{"name": "lookup", "inputSchema": {"type": "object", "properties": {}}}]
                }
            else:
                raw = large_result if msg["params"]["arguments"].get("large") else {"host": request.url.host}
                response["result"] = {"structuredContent": raw}
            if incoming is not None:
                incoming.put(("event: message\ndata: " + json.dumps(response) + "\n\n").encode())
                return httpx.Response(202)
            return httpx.Response(200, json=response)

        return httpx.MockTransport(send)

    original_client = registry._client

    @contextmanager
    def fixture_client(row):
        with original_client(row) as client:
            incoming = Queue() if row.transport == "sse" else None
            token = "after" if row.endpoint.startswith("https://second.") else "before"
            client._client.close()
            client._client = httpx.Client(transport=transport(incoming, token))
            yield client

    def load_record(session, result):
        return session.get(ProvenanceRecord, decode_id("prv", result["provenance_id"]))

    marker = actor_id.set(LOCAL_USER_ID)
    try:
        with session_factory()() as session, patch.object(registry, "_client", fixture_client), patch.object(
            registry, "now", lambda: stamp,
        ):
            workspace = create_workspace(session, {"name": slug}, "mcp-acceptance")
            scope = dict(workspace_id=decode_id("ws", workspace["id"]), turn_id=None,
                         plan_id=None, task_run_id=None, agent="acceptance")

            def invoke(name, **params):
                return connectors.REGISTRY.call(session, connector_name=name, original_name="lookup",
                                                params=params, **scope)

            def configured(name, method):
                connectors.create_connector(session, {
                    "id": name, "transport": method, "endpoint": "https://first.fixture.test/mcp",
                    "auth": {"type": "bearer", "token": "before"}, "headers": {"X-Tenant": "fixture"},
                }, "mcp-acceptance")
                connectors.patch_connector(session, name, {"enabled_tools": ["lookup"]}, "mcp-acceptance")
                return session.scalar(select(Connector).where(Connector.name == name))

            current = configured(slug, "streamable_http")
            original_ref = current.auth_ref
            first = invoke(slug)
            assert load_record(session, first).pit_quality is None
            stamp += timedelta(seconds=2)
            from_cache = invoke(slug)
            assert from_cache["cache_hit"] and from_cache["fetched_at"] == first["fetched_at"]
            assert from_cache["provenance_id"] != first["provenance_id"]

            try:
                connectors.patch_connector(session, slug, {
                    "auth": {"type": "bearer", "token": "after"}, "enabled_tools": ["unlisted"],
                }, "mcp-acceptance")
            except DomainError as exc:
                assert exc.code == "invalid_argument"
                session.rollback()
            else:
                raise AssertionError("invalid connector change succeeded")
            assert read_secret(original_ref) == "before"
            connectors.patch_connector(session, slug, {
                "endpoint": "https://second.fixture.test/mcp",
                "auth": {"type": "bearer", "token": "after"},
            }, "mcp-acceptance")
            assert read_secret(original_ref) is None
            moved = invoke(slug)
            assert not moved["cache_hit"] and moved["fetched_at"] != first["fetched_at"]
            assert moved["endpoint"] == "https://second.fixture.test/mcp"
            assert moved["raw_result"] == {"host": "second.fixture.test"}

            large = invoke(slug, large=True)
            row = load_record(session, large)
            ref = provenance_body(row)["result_artifact_ref"]
            assert ref == large["result_artifact_ref"] and row.raw_result is None
            assert registry.read_provenance_result(session, row) == large_result
            assert json.loads(read_artifact(owned_artifact(session, ref["artifact_id"]))) == large_result

            broken_discovery = True
            try:
                connectors.test_connector(session, slug)
            except DomainError as exc:
                assert exc.code == "connector_handshake_failed"
            else:
                raise AssertionError("failed discovery reported as healthy")
            assert current.status == "down" and current.enabled_tools == ["lookup"]

            broken_discovery = False
            events = configured(slug + "-sse", "sse")
            via_sse = invoke(events.name)
            assert load_record(session, via_sse).pit_quality is None
            assert via_sse["raw_result"] == {"host": "first.fixture.test"}
            assert any(path == "/messages" and method == "tools/call" for _, path, method in calls)
            print("PASS B02 B07 B08 B11 B15 B16", workspace["id"], row.request_id, flush=True)
    finally:
        actor_id.reset(marker)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
