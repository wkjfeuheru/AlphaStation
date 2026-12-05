import asyncio
import json
import logging
import os
import time
from collections.abc import Callable

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from .api.connectors import router as connectors_router
from .api.errors import domain_response, error_body, validation_response
from .api.files import router as files_router
from .api.provenance import router as provenance_router
from .api.knowledge import router as knowledge_router
from .api.delivery import router as delivery_router
from .api.settings import router as settings_router
from .api.system import router as system_router
from .api.threads import router as threads_router
from .api.workspaces import router as workspaces_router
from .core.domain import DomainError
from .core.ids import new_uuid, encode_id
from .core.infra import bucket_name, database_url, object_store, redis_client

from finance_multiagent.governance.auth import authenticate
from finance_multiagent.events import outbox as _outbox  # noqa: F401
from .api.automations import router as automations_router
from .api.operations import router as operations_router
from .api.accounts import router as accounts_router

from contextlib import asynccontextmanager, ExitStack

LOG = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app):
    from .db.session import session_factory
    from finance_multiagent.runtime.turns.conversation import concurrency_limit

    def warm_database():
        # Hold each connection until the pool has room for the first eight simultaneous turns.
        with ExitStack() as connections:
            engine = session_factory().kw["bind"]
            for _ in range(min(8, concurrency_limit())):
                connections.enter_context(engine.connect())

    if os.getenv("POSTGRES_USER"):
        await asyncio.to_thread(warm_database)
    yield


app = FastAPI(title="Finance-MultiAgent", version="0.1.0", dependencies=[Depends(authenticate)], lifespan=lifespan)
app.include_router(accounts_router)
app.include_router(operations_router)
app.include_router(automations_router)
started = time.monotonic()
from .api.planning import router as planning_router
from .api.approvals import router as approval_router
app.include_router(approval_router)
app.include_router(planning_router)
app.include_router(workspaces_router)
app.include_router(files_router)
app.include_router(threads_router)
app.include_router(connectors_router)
app.include_router(provenance_router)
app.include_router(knowledge_router)
app.include_router(delivery_router)
app.include_router(settings_router)
app.include_router(system_router)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request.state.request_id = encode_id("req", new_uuid())
    from .core.telemetry import span
    with span("http.request", method=request.method, request_id=request.state.request_id) as current:
        response = await call_next(request)
        route=request.scope.get("route")
        current.set_attribute("route", route.path if route else "unknown")
        current.set_attribute("http.status_code",response.status_code)
    response.headers["X-Request-Id"] = request.state.request_id
    return response


@app.exception_handler(DomainError)
async def domain_errors(request: Request, exc: DomainError):
    return domain_response(request, exc)


@app.exception_handler(RequestValidationError)
async def validation_errors(request: Request, exc: RequestValidationError):
    return validation_response(request, exc)


@app.exception_handler(Exception)
async def unhandled_errors(request: Request, exc: Exception):
    LOG.exception("unhandled %s %s", request.method, request.url.path)
    return JSONResponse(error_body("internal_error", "服务暂时不可用", request), status_code=500)


def postgres_ready():
    engine = create_engine(database_url(), poolclass=NullPool)
    with engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar() is not None


def redis_ready():
    with redis_client() as client:
        return client.ping()


def local_status(probe: Callable[[], bool]) -> str:
    try:
        return "ok" if probe() else "unavailable"
    except Exception:
        # Driver errors may include credentials or endpoint details.
        return "unavailable"


async def external_status(client: httpx.AsyncClient, service: str) -> str:
    prefix = service.upper()
    url = os.getenv(prefix + "_URL", "").strip()
    if not url:
        return "unconfigured"
    key = os.getenv(prefix + "_KEY")
    headers = {"Authorization": "Bearer " + key} if key else {}
    if service == "data_gateway" and key:
        headers = {"X-api-key": key}
    try:
        async with asyncio.timeout(4):
            if service == "model":
                models = [os.getenv("MODEL_" + tier) for tier in ("FAST", "STANDARD", "STRONG")]
                if not all(models):
                    return "unconfigured"
                response = await client.get(url.rstrip("/") + "/models", headers=headers)
                response.raise_for_status()
                available = {item["id"] for item in response.json()["data"]}
                return "ok" if all(model in available for model in models) else "unavailable"
            # Streamable HTTP MCP initialize checks the configured protocol endpoint.
            headers["Accept"] = "application/json, text/event-stream"
            payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "alphastation-readiness", "version": app.version}}}
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                response.raise_for_status()
                session = response.headers.get("mcp-session-id")
                try:
                    if "text/event-stream" in response.headers.get("content-type", ""):
                        async for line in response.aiter_lines():
                            if line.startswith("data:") and line[5:].strip():
                                message = json.loads(line[5:])
                                if message.get("id") == 1:
                                    break
                        else:
                            return "unavailable"
                    else:
                        message = json.loads(await response.aread())
                    return "ok" if "serverInfo" in message.get("result", {}) else "unavailable"
                finally:
                    if session:
                        await client.delete(url, headers={**headers, "Mcp-Session-Id": session})
    except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return "unavailable"


async def probe_dependencies():
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        probes = {
            "postgres": asyncio.to_thread(local_status, postgres_ready),
            "redis": asyncio.to_thread(local_status, redis_ready),
            "minio": asyncio.to_thread(local_status, lambda: object_store().bucket_exists(bucket_name())),
            **{name: external_status(client, name) for name in ("data_gateway", "knowledge", "model")},
        }
        return dict(zip(probes, await asyncio.gather(*probes.values()), strict=True))


_ready_lock = asyncio.Lock()
_ready_snapshot = None
_ready_until = 0.0
_ready_checked_at = None


async def dependency_checks():
    from email.utils import formatdate
    global _ready_snapshot, _ready_until, _ready_checked_at
    async with _ready_lock:
        if _ready_snapshot is None or time.monotonic() >= _ready_until:
            _ready_snapshot = await probe_dependencies()
            _ready_checked_at = formatdate(usegmt=True)
            _ready_until = time.monotonic() + 10
        return _ready_snapshot


@app.get("/healthz")
def health():
    return {"status": "ok", "version": app.version, "uptime_s": int(time.monotonic() - started)}


@app.get("/readyz")
async def ready(checks: dict = Depends(dependency_checks)):
    core_ready = all(checks.get(name) == "ok" for name in ("postgres", "redis", "minio"))
    status = "ok" if core_ready and all(value == "ok" for value in checks.values()) else "degraded"
    return JSONResponse({"status": status, "checks": checks},
                        headers={"Last-Modified": _ready_checked_at} if _ready_checked_at else {},
                        status_code=200 if core_ready else 503)
