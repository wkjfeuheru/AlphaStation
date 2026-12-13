import asyncio
import json

import httpx
import pytest

from finance_multiagent.composition.web import app
from finance_multiagent.application.operations.health import dependency_checks


def get(path):
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(path)
    return asyncio.run(request())


def test_liveness_does_not_depend_on_external_services():
    response = get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["uptime_s"] >= 0
    assert response.json()["version"]


@pytest.mark.parametrize(("local", "external", "status", "code"), [
    ("ok", "ok", "ok", 200),
    ("ok", "unconfigured", "degraded", 200),
    ("unavailable", "unconfigured", "degraded", 503),
])
def test_readiness_contract(local, external, status, code):
    checks = dict(postgres=local, redis=local, minio=local,
                  data_gateway=external, knowledge=external, model=external)
    app.dependency_overrides[dependency_checks] = lambda: checks
    try:
        result = get("/readyz")
        assert result.status_code == code
        assert result.json() == {"status": status, "checks": checks}
    finally:
        app.dependency_overrides.clear()


def test_unhandled_error_returns_json_not_plain_internal_server_error(monkeypatch):
    monkeypatch.setenv("FMA_AUTH_MODE", "local")
    from starlette.testclient import TestClient

    @app.get("/__test_unhandled_error")
    def boom():
        raise RuntimeError("secret-token")

    try:
        response = TestClient(app, raise_server_exceptions=False).get("/__test_unhandled_error")
        assert response.status_code == 500
        assert "json" in response.headers.get("content-type", "")
        body = response.json()
        assert body["error"]["code"] == "internal_error"
        assert "Internal Server Error" not in (body["error"].get("message") or "")
        assert "secret-token" not in json.dumps(body)
    finally:
        app.router.routes = [route for route in app.router.routes if getattr(route, "path", None) != "/__test_unhandled_error"]

@pytest.mark.parametrize("failed", ["postgres", "redis", "minio"])
def test_single_core_failure_marks_service_unready(failed):
    checks = dict.fromkeys(("postgres", "redis", "minio", "model"), "ok")
    checks[failed] = "unavailable"
    app.dependency_overrides[dependency_checks] = lambda: checks
    try:
        assert get("/readyz").status_code == 503
    finally:
        app.dependency_overrides.pop(dependency_checks)


def test_concurrent_readiness_checks_share_a_probe(monkeypatch):
    from finance_multiagent.application.operations import health as main
    calls = []
    async def probe():
        calls.append(1)
        await asyncio.sleep(0)
        return {"postgres":"ok"}
    monkeypatch.setattr(main, "probe_dependencies", probe)
    monkeypatch.setattr(main, "_ready_snapshot", None)
    monkeypatch.setattr(main, "_ready_lock", asyncio.Lock())
    monkeypatch.setattr(main, "_ready_until", 0)
    async def exercise():
        assert await asyncio.gather(*(dependency_checks() for _ in range(12))) == [{"postgres":"ok"}] * 12
        monkeypatch.setattr(main, "_ready_until", 0)
        await dependency_checks()
    asyncio.run(exercise())
    assert len(calls) == 2


@pytest.mark.parametrize("size,expected", [(1024, True), (768, False), (None, False)])
def test_vector_readiness_is_read_only(monkeypatch, size, expected):
    from finance_multiagent.application.operations.health import vector_store_ready
    from finance_multiagent.infrastructure.storage.vectors import Vectors

    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY", "1")
    monkeypatch.setenv("FMA_DASHSCOPE_EMBEDDING_DIMENSIONS", "1024")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-only")

    def inspect(self, method, *, missing):
        assert method == "GET" and missing
        if size:
            return {"config": {"params": {"vectors": {"size": size, "distance": "Cosine"}}}}

    monkeypatch.setattr(Vectors, "call", inspect)
    assert vector_store_ready() is expected
