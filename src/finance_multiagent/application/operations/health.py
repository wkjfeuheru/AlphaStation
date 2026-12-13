"""Dependency probes and their short-lived readiness cache."""
import asyncio
import json
import os
import time
from collections.abc import Callable
import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from finance_multiagent.infrastructure.persistence.session import database_url
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.infrastructure.storage.objects import object_store, bucket_name

_ready_lock = asyncio.Lock()
_ready_snapshot = None
_ready_until = 0.0
_ready_checked_at = None


def postgres_ready():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    engine = create_engine(database_url(), poolclass=NullPool)
    with engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == head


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
    prefix = "FMA_IWENCAI_MCP" if service == "iwencai" else service.upper()
    url = os.getenv(prefix + "_URL", "").strip()
    if not url:
        return "unconfigured"
    key = os.getenv(prefix + ("_TOKEN" if service == "iwencai" else "_KEY"))
    if service == "iwencai" and not key:
        return "unconfigured"
    headers = {"Authorization": "Bearer " + key} if key else {}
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
                "clientInfo": {"name": "alphastation-readiness", "version": "0.1.0"}}}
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


def vector_store_ready():
    from finance_multiagent.infrastructure.storage import embedding
    from finance_multiagent.infrastructure.storage.vectors import Vectors

    provider = embedding.provider()
    collection = Vectors(provider.collection).call("GET", missing=True)
    if collection is None:
        # Collections are created lazily, never by a health check.
        return False
    params = collection["config"]["params"]["vectors"]
    return params["size"] == provider.dimensions and params["distance"] == "Cosine"


async def probe_dependencies():
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        probes = {
            "postgres": asyncio.to_thread(local_status, postgres_ready),
            "redis": asyncio.to_thread(local_status, redis_ready),
            "minio": asyncio.to_thread(local_status, lambda: object_store().bucket_exists(bucket_name())),
            **{name: external_status(client, name) for name in ("iwencai", "model")},
        }
        if os.getenv("FMA_S5_SEMANTIC_MEMORY") == "1":
            probes["qdrant"] = asyncio.to_thread(local_status, vector_store_ready)
        return dict(zip(probes, await asyncio.gather(*probes.values()), strict=True))


async def dependency_checks():
    from email.utils import formatdate
    global _ready_snapshot, _ready_until, _ready_checked_at
    async with _ready_lock:
        if _ready_snapshot is None or time.monotonic() >= _ready_until:
            _ready_snapshot = await probe_dependencies()
            _ready_checked_at = formatdate(usegmt=True)
            _ready_until = time.monotonic() + 10
        return _ready_snapshot

