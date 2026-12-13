import asyncio
import json

import httpx
import pytest

from finance_multiagent.application.operations.health import external_status
from finance_multiagent.infrastructure.mcp.client import McpClient
from finance_multiagent.shared.errors import DomainError


def probe(service, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await external_status(client, service)
    return asyncio.run(run())


@pytest.mark.parametrize(("ids", "expected"), [
    (["fast", "standard", "strong"], "ok"), (["fast", "standard"], "unavailable"),
])
def test_model_probe_checks_credentials_path_and_configured_tiers(monkeypatch, ids, expected):
    monkeypatch.setenv("MODEL_URL", "https://models.example/v1")
    monkeypatch.setenv("MODEL_KEY", "test-key")
    for tier in ("fast", "standard", "strong"):
        monkeypatch.setenv("MODEL_" + tier.upper(), tier)

    def models(request):
        assert request.url.path == "/v1/models"
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(200, json={"data": [{"id": name} for name in ids]})
    assert probe("model", models) == expected


def test_unconfigured_model_makes_no_request(monkeypatch):
    monkeypatch.delenv("MODEL_URL", raising=False)
    assert probe("model", lambda _: pytest.fail("unexpected network request")) == "unconfigured"


@pytest.mark.parametrize("sse", [True, False])
def test_mcp_probe_checks_handshake_and_releases_session(monkeypatch, sse):
    monkeypatch.setenv("FMA_IWENCAI_MCP_TOKEN", "fixture")
    monkeypatch.setenv("FMA_IWENCAI_MCP_URL", "http://knowledge.example/mcp")
    calls = []

    def mcp(request):
        calls.append(request.method)
        if request.method == "DELETE":
            assert request.headers["mcp-session-id"] == "session-1"
            return httpx.Response(204)
        assert json.loads(request.content)["method"] == "initialize"
        body = {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "fixture"}}}
        headers = {"mcp-session-id": "session-1"}
        if sse:
            return httpx.Response(200, headers={**headers, "content-type": "text/event-stream"},
                                  text="data: " + json.dumps(body) + "\n\n")
        return httpx.Response(200, headers=headers, json=body)
    assert probe("iwencai", mcp) == "ok"
    assert calls == ["POST", "DELETE"]


def test_mcp_rejects_non_protocol_success_page(monkeypatch):
    monkeypatch.setenv("FMA_IWENCAI_MCP_TOKEN", "fixture")
    monkeypatch.setenv("FMA_IWENCAI_MCP_URL", "http://data.example/mcp")
    assert probe("iwencai", lambda _: httpx.Response(200, text="<html>")) == "unavailable"


def test_iwencai_probe_uses_separate_service_token(monkeypatch):
    monkeypatch.setenv("FMA_IWENCAI_MCP_TOKEN", "fixture")
    monkeypatch.setenv("FMA_IWENCAI_MCP_URL", "https://example.test/mcp/a-share")
    monkeypatch.setenv("FMA_IWENCAI_MCP_TOKEN", "fixture")

    def gateway(request):
        assert request.headers.get("authorization") == "Bearer fixture"
        assert "x-api-key" not in request.headers
        return httpx.Response(200, json={"id": 1, "result": {"serverInfo": {"name": "fixture"}}})

    assert probe("iwencai", gateway) == "ok"


def test_fuyao_tool_call_preserves_rate_limit_and_retry_after():
    with McpClient("https://example.test/mcp/a-share", "fixture", header_name="X-api-key") as client:
        def throttled(request):
            assert request.headers["X-api-key"] == "fixture"
            assert "Authorization" not in request.headers
            assert json.loads(request.content)["method"] == "tools/call"
            return httpx.Response(429, headers={"Retry-After": "3"})

        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(throttled))
        with pytest.raises(DomainError) as exc:
            client.call_tool("get_a_share_prices_snapshot", {"thscode": "600519.SH"})
        assert exc.value.code == "rate_limited"
        assert exc.value.details["retry_after"] == "3"


def test_slow_knowledge_call_has_its_own_read_deadline(monkeypatch):
    from finance_multiagent.application.api.errors import STATUS
    # Assert configured limits independently of CPU scheduling elapsed time.
    monkeypatch.setattr("finance_multiagent.infrastructure.mcp.deadline.monotonic", lambda: 1000.0)

    with McpClient("http://knowledge.example/mcp/knowledge", tool_read_timeout=125) as client:
        def timed_out(request):
            timeout = request.extensions["timeout"]
            assert timeout["read"] == 125 and timeout["connect"] == 20
            raise httpx.ReadTimeout("timed out")

        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(timed_out))
        with pytest.raises(DomainError) as exc:
            client.call_tool("search_research", {"query": "半导体"})
        assert exc.value.code == "upstream_timeout" and exc.value.retryable
        assert STATUS[exc.value.code] == 504
