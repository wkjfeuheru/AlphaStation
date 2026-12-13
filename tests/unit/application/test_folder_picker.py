import asyncio

import httpx

from finance_multiagent.composition.web import app


def post(path, payload=None):
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(path, json=payload or {})
    return asyncio.run(request())


def test_folder_picker_is_unsupported_in_container(monkeypatch):
    monkeypatch.setenv("FMA_AUTH_MODE", "local")
    response = post("/api/v1/system/folder-picker", {"initial_path": "/data"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "unsupported_environment"
    assert error["request_id"].startswith("req_")
    assert response.headers["x-request-id"] == error["request_id"]
