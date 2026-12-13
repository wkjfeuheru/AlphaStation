"""Construct and close process resources; run state only receives injected references."""
from threading import RLock

from ..harness.runtime.sandbox import SandboxManager
from ..harness.runtime.context import RuntimeServices
from ..infrastructure.sandbox import broker

_lock = RLock()
_sandbox = None


def sandbox_manager():
    global _sandbox
    with _lock:
        if _sandbox is None:
            _sandbox = SandboxManager(broker)
        return _sandbox


def runtime_services(*, gateway, budget, emit, owner=None):
    artifacts = None
    if owner:
        from finance_multiagent.application.delivery.artifacts import ResearchArtifacts
        artifacts = ResearchArtifacts(owner)
    return RuntimeServices(gateway, sandbox_manager(), artifacts, budget, emit)


def close_services():
    global _sandbox
    with _lock:
        if _sandbox is not None:
            _sandbox.close()
            _sandbox = None
    from .agents import checkpointer
    from .models import _model_client
    from ..infrastructure.persistence import session
    from ..infrastructure.cache import redis
    # Factories keep configuration, not loop-bound async SDK clients.
    session.close()
    if hasattr(checkpointer, "saver"):
        del checkpointer.saver
    redis.close()
    _model_client.cache_clear()
    from ..infrastructure.events.tracing import close as close_tracing
    close_tracing()


import os
from ..infrastructure.mcp.client import McpClient, SseMcpClient
from ..infrastructure.storage.secrets import read_secret
from ..application.sources.transports import business_headers

def mcp_client_factory(connector):
    from ..infrastructure.mcp.iwencai import IwencaiMcpClient
    headers = connector.headers_json or {}
    client = IwencaiMcpClient if connector.name == "iwencai" else SseMcpClient if connector.transport == "sse" else McpClient
    return client(
        connector.endpoint, read_secret(connector.auth_ref),
        header_name=headers.get("header_name") if headers.get("auth_type") == "header" else None,
        tool_read_timeout=float(os.getenv("FMA_IWENCAI_MCP_TIMEOUT", "40")) if connector.name == "iwencai" else None,
        headers=business_headers(headers),
    )



def model_budget_store():
    from finance_multiagent.infrastructure.persistence.model_budget import ModelBudgetStore
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.application.research import budget as execution_budget
    from finance_multiagent.infrastructure.events.streams import publish_thread
    return ModelBudgetStore(sessions=lambda: budget.session_factory()(), ttl=budget.reservation_ttl_hours,
        execution=execution_budget, authority=budget.model_authority, warn=budget._warn, publish=publish_thread)


def shell_runtime():
    from ..harness.runtime.shell import ShellRuntime
    from ..infrastructure.filesystem.archive import pack, unpack
    return ShellRuntime(sandbox_manager(), pack, unpack)
