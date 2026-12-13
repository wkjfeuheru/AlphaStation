import asyncio
import time
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from finance_multiagent.infrastructure.sandbox import isolated as broker


@pytest.mark.parametrize("restart", [False, True])
def test_broker_recovers_lost_start_without_worker(monkeypatch, tmp_path, restart):
    monkeypatch.setenv("FMA_S4_SANDBOX", "1")
    ident = uuid4()
    digest = "sha256:" + "1" * 64
    spec = broker.Start(language="python", image=digest, fingerprint=digest, deadline=time.time()+10,
                        code="pass", inputs={}, materials={}, files={}, outputs=[], contracts={})
    running = False
    exists = False
    unavailable = False
    def engine(request):
        if unavailable:
            raise httpx.ConnectError("temporary transport outage", request=request)
        nonlocal running, exists
        url = request.url.path
        if "/images/" in url:
            return httpx.Response(200, json={"Id":digest})
        if url.endswith("/create"):
            exists = True
            return httpx.Response(201)
        if url.endswith("/start"):
            running = True
            raise httpx.ReadTimeout("lost start response", request=request)
        if url.endswith("/kill"):
            running = False
            return httpx.Response(204)
        if request.method == "DELETE":
            assert not running
            exists = False
            return httpx.Response(204)
        return httpx.Response(200, json={"Config":{"Labels":{"fma.s4.execution":str(ident),
            "fma.s4.project":broker.PROJECT}}, "State":{"Running":running,"ExitCode":0}}) if exists else httpx.Response(404)
    monkeypatch.setattr(broker, "environment", lambda: None)
    monkeypatch.setattr(broker, "client", lambda: httpx.AsyncClient(base_url="http://engine",
                        transport=httpx.MockTransport(engine)))
    monkeypatch.setattr(broker, "ROOT", tmp_path)
    monkeypatch.setattr(broker, "jobs", {})
    server = Mock(wait_closed=AsyncMock())
    monkeypatch.setattr(asyncio, "start_unix_server", AsyncMock(return_value=server), raising=False)
    monkeypatch.setattr(broker.os, "chmod", lambda *_: None)
    async def scenario():
        nonlocal unavailable
        with pytest.raises(HTTPException, match="sandbox_start_unconfirmed"):
            await broker.start(ident, spec)
        assert running
        assert broker.state(broker.directory(ident))["deadline"] == spec.deadline
        unavailable = True
        await broker.reconcile_once()
        assert running and broker.state(broker.directory(ident))["status"] == "uncertain"
        unavailable = False
        if restart:
            broker.jobs.clear()  # New process retains only state.json and Docker labels.
        async with broker.lifespan(None):
            async with asyncio.timeout(2):
                while broker.state(broker.directory(ident))["status"] != "exited":
                    await asyncio.sleep(.01)
        assert broker.state(broker.directory(ident))["status"] == "exited"
        assert not running and not exists and ident not in broker.jobs
    asyncio.run(scenario())
