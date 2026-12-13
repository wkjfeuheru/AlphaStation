"""Validate control edges independently of the values passed through named ports."""

from copy import deepcopy
import fnmatch

from finance_multiagent.shared.errors import require

from finance_multiagent.application.sources.surface import DATA_CAPABILITIES as DATA

PROFILE = {
    "leader": DATA | {"skill", "artifact", "memory", "compute", "files"},
    "data-research": {
        "skill",
        "artifact",
        "evidence",
        "files",
        "data.market",
        "data.financial",
        "data.disclosure",
        "data.news",
    },
    "financial-analysis": {"skill", "artifact", "compute"},
    "review": {"skill", "artifact"},
}




def capabilities(profile, grant):
    allowed = PROFILE.get(profile, set())
    role = workflow_role(profile)
    if role:
        from finance_multiagent.application.sources.iwencai import TOOLS
        allowed = {"skill", "artifact", "compute", "files"} | {
            TOOLS[name.split("::", 1)[1]]["capability"]
            for name in role.tools if name.startswith("iwencai::")
        }
    require(grant is None or isinstance(grant, dict), "tool_grant_invalid", "授权必须是对象")
    declared = (grant or {}).get("capabilities")
    deny = (grant or {}).get("deny", [])
    require(
        declared is None or isinstance(declared, list) and all(isinstance(c, str) for c in declared),
        "tool_grant_invalid",
        "capabilities 须为字符串列表",
    )
    require(
        isinstance(deny, list) and all(isinstance(p, str) for p in deny),
        "tool_grant_invalid",
        "deny 须为模式列表",
    )
    caps = set(allowed if declared is None else declared)
    require((profile in PROFILE or role is not None) and caps <= allowed,
            "tool_grant_invalid", "任务授权超出画像允许范围")
    return caps


def workflow_role(profile):
    """Reuse current role definitions for research nodes in stored workflows."""
    if profile in {"industry_analyst", "financial_analyst"}:
        from finance_multiagent.application.research.roles import active
        return active(profile)
    return None


def effective_tools(profile, grant, enabled, required=None):
    caps = capabilities(profile, grant)
    role = workflow_role(profile)
    denied = (grant or {}).get("deny", [])
    visible = [
        t
        for t in enabled
        if t.permits(caps)
        and (role is None or t.qualified_name in role.tools)
        and not any(fnmatch.fnmatchcase(t.qualified_name, pat) for pat in denied)
    ]
    if required is None:
        return visible
    covered = {c for t in visible for c in t.capabilities if c in caps}
    missing = sorted(set(required) - covered)
    require(not missing, "capability_unavailable", "缺少已授权的 MCP 能力", {"missing_capabilities": missing})
    return [t for t in visible if set(required).intersection(t.capabilities, caps)]






def workflow_graph(snapshot, activated):
    require(
        isinstance(activated, list)
        and all(isinstance(x, str) for x in activated)
        and len(set(activated)) == len(activated)
        and set(activated) <= set(snapshot["optional_task_ids"]),
        "optional_task_unknown",
        "模板没有声明该可选节点",
    )
    rows = deepcopy(snapshot["tasks"] + [s for s in snapshot["optional_tasks"] if s["id"] in activated])
    graph = {}
    for s in rows:
        bindings = {}
        for port, ref in s.get("input_bindings", {}).items():
            key, out = ref.split(".", 1)
            bindings[port] = {"kind": "task_output", "task_key": key, "port": out}
        graph[s["id"]] = {
            **s,
            "task_key": s["id"],
            **({"tool_grant":{"capabilities":["skill"]}} if s["id"] in {"draft","review"} else {}),
            "input_bindings": bindings,
            "outputs_spec": {p: "json" for p in s["outputs"]},
        }
    for s in rows:
        for sink in s.get("attaches_to", []) + ([s["insert_before"]] if s.get("insert_before") else []):
            if sink in graph:
                graph[sink]["deps"].append(s["id"])
                for port in s["outputs"]:
                    graph[sink]["input_bindings"][s["id"] + "_" + port] = {
                        "kind": "task_output",
                        "task_key": s["id"],
                        "port": port,
                    }
    specs = list(graph.values())
    validate_graph(specs)
    return specs

from finance_multiagent.harness.capabilities.planning.graph import plan_input_name, validate_graph
