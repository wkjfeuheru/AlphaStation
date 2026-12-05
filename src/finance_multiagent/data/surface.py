import fnmatch
from dataclasses import dataclass

from ..core.domain import DomainError

LEADER_DIRECT = ("data.disclosure", "data.financial", "data.market", "files")
FUYAO_DENY = ("news", "hk-share", "*news*", "*hk-share*")
KNOWLEDGE_DENY = ("*quote*", "*kline*", "*price*")


@dataclass(frozen=True)
class ToolView:
    server_id: str | None
    original_name: str
    qualified_name: str
    capabilities: tuple[str, ...]
    pit_quality: str | None

    def ensure_callable(self, *, connector_enabled, enabled_tools):
        if self.server_id and not connector_enabled:
            raise DomainError("upstream_unavailable", "连接器已关闭", {"source": self.server_id}, retryable=True)
        if self.original_name not in enabled_tools:
            raise DomainError("unknown_tool", "工具未启用", {"tool": self.qualified_name})


def classify_tool(server_id, original_name):
    from finance_multiagent.data.financekb import DOMAINS
    lowered = original_name.lower()
    if server_id == "fuyao":
        capabilities = ("data.news",) if _matches(original_name, FUYAO_DENY) else (
            ("data.financial",) if any(token in lowered for token in ("financ", "balance", "income", "cash", "statement", "ratio"))
            else ("data.market",)
        )
        pit = "snapshot_only"
    elif server_id == "financekb":
        capabilities = ("data.market",) if _matches(original_name, KNOWLEDGE_DENY) else ("data.disclosure",)
        pit = "not_applicable"
    elif server_id in DOMAINS:
        cap = DOMAINS[server_id].get(original_name)
        capabilities = (cap,) if cap else ()
        pit = "snapshot_only"
    elif server_id == "workspace-files":
        capabilities = ("files",)
        pit = "not_applicable"
    else:
        capabilities = _user_capabilities(lowered)
        pit = "unknown"
    return ToolView(server_id, original_name, f"{server_id}::{original_name}", capabilities, pit)


def preset_enabled_tools(server_id, names):
    from finance_multiagent.data.financekb import DOMAINS
    if server_id in DOMAINS and server_id != "financekb":
        return []
    deny = FUYAO_DENY if server_id == "fuyao" else KNOWLEDGE_DENY if server_id == "financekb" else ()
    return [name for name in names if not _matches(name, deny)]


def turn_surface():
    return [
        ToolView(None, "plan.create", "plan.create", ("orchestrate",), None),
        ToolView(None, "skill.discover", "skill.discover", ("skill",), None),
        ToolView(None, "calculator", "calculator", ("compute",), None),
        ToolView(None, "memory.read", "memory.read", ("memory",), None),
        ToolView(None, "memory.write", "memory.write", ("memory",), None),
        ToolView(None, "memory.search", "memory.search", ("memory",), None),
        ToolView(None, "memory.promote", "memory.promote", ("memory",), None),
        ToolView(None, "files.list", "files.list", ("files",), None),
        ToolView(None, "files.read", "files.read", ("files",), None),
        ToolView(None, "files.parse_pdf", "files.parse_pdf", ("files",), None),
    ]


def direct_research_surface(listed, enabled_by_server):
    allowed = []
    for tool in listed:
        enabled = enabled_by_server.get(tool.server_id, [])
        if tool.original_name not in enabled:
            continue
        if not set(tool.capabilities) & set(LEADER_DIRECT):
            continue
        allowed.append(tool)
    return sorted(allowed, key=lambda item: item.qualified_name)


def _matches(name, patterns):
    return any(fnmatch.fnmatch(name.lower(), pattern.lower()) for pattern in patterns)


def _user_capabilities(lowered):
    found = []
    if any(token in lowered for token in ("quote", "kline", "price", "market")):
        found.append("data.market")
    if any(token in lowered for token in ("financ", "statement", "ratio")):
        found.append("data.financial")
    if any(token in lowered for token in ("search", "chunk", "doc", "filing", "kb")):
        found.append("data.disclosure")
    if any(token in lowered for token in ("macro", "economic_calendar")):
        found.append("data.macro")
    if any(token in lowered for token in ("industry", "sector")):
        found.append("data.industry")
    return tuple(found)
