"""Trusted source declarations. Remote tool names and annotations never grant capabilities."""
from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.serialization import digest
from .iwencai import RETIRED_SOURCES, TOOLS


DataCapability = Literal["data.market", "data.financial", "data.disclosure", "data.news", "data.macro", "data.industry"]
DATA_CAPABILITIES = frozenset(get_args(DataCapability))


class CustomToolContract(BaseModel):
    """Administrator-reviewed metadata scoped to one workspace source policy."""
    model_config = ConfigDict(extra="forbid")
    capabilities: list[DataCapability] = Field(min_length=1, max_length=len(DATA_CAPABILITIES))
    read_only: StrictBool
    caller_modes: list[Literal["direct"]] = Field(min_length=1, max_length=1)


def connector_hash(connector):
    return digest([str(connector.id), connector.transport, connector.endpoint])


@dataclass(frozen=True)
class ToolView:
    server_id: str
    original_name: str
    qualified_name: str
    capabilities: tuple[str, ...]
    pit_quality: str
    read_only: bool
    caller_modes: frozenset[str]
    contract_hash: str | None = None

    def permits(self, capabilities):
        return (self.read_only and "direct" in self.caller_modes and bool(self.capabilities)
                and set(self.capabilities) <= capabilities)

    def ensure_callable(self, *, connector_enabled, enabled_tools):
        if self.server_id and not connector_enabled:
            raise DomainError("upstream_unavailable", "连接器已关闭", {"source": self.server_id}, retryable=True)
        if self.original_name not in enabled_tools:
            raise DomainError("unknown_tool", "工具未启用", {"tool": self.qualified_name})


def classify_tool(server_id, original_name, *, policy=None):
    name = f"{server_id}::{original_name}"
    if server_id == "iwencai":
        entry = TOOLS.get(original_name)
        if entry:
            return ToolView(server_id, original_name, name, (entry["capability"],), "unknown",
                            entry.get("read_only") is True, frozenset(entry.get("caller_modes", ())))
    elif server_id == "workspace-files":
        from finance_multiagent.application.workspaces.tool_files import TOOLS as files
        if any(item["name"] == original_name for item in files):
            return ToolView(server_id, original_name, name, ("files",), "not_applicable", True, frozenset({"direct"}))
    elif server_id not in RETIRED_SOURCES and policy is not None:
        use = policy.use
        try:
            contract = CustomToolContract.model_validate(use.get("tool_contract"))
        except ValidationError:
            # Pre-migration or invalid declarations cannot expose an external tool.
            contract = None
        if contract:
            caps = tuple(sorted(set(contract.capabilities)))
            return ToolView(server_id, original_name, name, caps, "unknown", contract.read_only,
                            frozenset(contract.caller_modes), digest([use["schema_hash"], use["connector_hash"], caps]))
    return ToolView(server_id, original_name, name, (), "unknown", False, frozenset())


def preset_enabled_tools(server_id, names):
    if server_id in RETIRED_SOURCES:
        return []
    return [name for name in names if name in TOOLS] if server_id == "iwencai" else list(names)
