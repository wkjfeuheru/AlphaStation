"""Validate control edges independently of the values passed through named ports."""

from copy import deepcopy
import fnmatch
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import re

from ...core.domain import DomainError

DATA = {"data.market", "data.financial", "data.disclosure", "data.news", "data.macro", "data.industry"}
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
    "domain-research": {"skill", "compute", "artifact", "data.macro", "data.industry", "data.disclosure"},
    "financial-analysis": {"skill", "artifact", "compute"},
    "review": {"skill", "artifact"},
}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def require(condition, code, message, details=None):
    if not condition:
        raise DomainError(code, message, details)


def capabilities(profile, grant):
    allowed = PROFILE.get(profile, set())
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
    require(profile in PROFILE and caps <= allowed, "tool_grant_invalid", "任务授权超出画像允许范围")
    return caps


def effective_tools(profile, grant, enabled, required=None):
    caps = capabilities(profile, grant)
    denied = (grant or {}).get("deny", [])
    visible = [
        t
        for t in enabled
        if caps.intersection(t.capabilities)
        and not any(fnmatch.fnmatchcase(t.qualified_name, pat) for pat in denied)
    ]
    if required is None:
        return visible
    covered = {c for t in visible for c in t.capabilities if c in caps}
    missing = sorted(set(required) - covered)
    require(not missing, "capability_unavailable", "缺少已授权的 MCP 能力", {"missing_capabilities": missing})
    return [t for t in visible if set(required).intersection(t.capabilities, caps)]


def plan_input_name(binding):
    name = binding.get("name")
    require(isinstance(name, str) and name.strip(), "binding_invalid", "无效的计划输入绑定")
    return name


def validate_graph(specs):
    require(
        isinstance(specs, list) and 0 < len(specs) <= 128 and all(isinstance(s, dict) for s in specs),
        "delegated_graph_invalid",
        "任务图必须包含 1 至 128 个节点",
    )
    keys = [s.get("task_key") for s in specs]
    require(
        all(isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", k) for k in keys)
        and len(set(keys)) == len(keys),
        "delegated_graph_invalid",
        "任务键无效或重复",
    )
    nodes = dict(zip(keys, specs))
    sorter = TopologicalSorter()
    for key, spec in nodes.items():
        deps = spec.get("deps", [])
        require(
            isinstance(deps, list)
            and all(isinstance(d, str) and d in nodes for d in deps)
            and len(set(deps)) == len(deps),
            "binding_invalid",
            "前驱不存在或重复",
        )
        sorter.add(key, *deps)
        require(
            isinstance(spec.get("input_bindings", {}), dict)
            and isinstance(spec.get("outputs_spec", {}), dict)
            and all(
                isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", k)
                for k in spec.get("outputs_spec", {})
            ),
            "binding_invalid",
            "命名端口必须是对象，端口名须为有效标识符",
        )
        for binding in spec.get("input_bindings", {}).values():
            require(isinstance(binding, dict), "binding_invalid", "输入必须声明绑定类型")
            kind = binding.get("kind")
            if kind == "task_output":
                parent = binding.get("task_key")
                require(
                    isinstance(parent, str)
                    and isinstance(binding.get("port"), str)
                    and parent in deps
                    and isinstance(nodes[parent].get("outputs_spec", {}), dict)
                    and binding.get("port") in nodes[parent].get("outputs_spec", {}),
                    "binding_invalid",
                    "只能引用直接前驱声明的输出端口",
                )
            elif kind == "literal":
                require("value" in binding or "literal" in binding, "binding_invalid", "缺少字面值")
            else:
                require(kind == "plan_input", "binding_invalid", "无效的计划输入绑定")
                plan_input_name(binding)
    try:
        return list(sorter.static_order())
    except CycleError as error:
        raise DomainError("dag_cycle", "依赖图中存在环") from error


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
