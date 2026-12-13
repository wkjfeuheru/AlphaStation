"""Planning schemas and graph validation independent of roles, SQL and research workflows."""
from graphlib import CycleError, TopologicalSorter
from typing import Literal
import re
from pydantic import BaseModel, ConfigDict, Field
from finance_multiagent.harness.ports.sandbox import Program
from finance_multiagent.shared.errors import DomainError, require

class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    kind: Literal["tool", "ptc", "agent"]
    objective: str = Field(min_length=1, max_length=2000)
    tool: str | None = Field(default=None, max_length=200)
    role_id: str | None = Field(default=None, max_length=80)
    program: Program | None = None
    arguments: dict = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=128)


class Coverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[str] = Field(min_length=1, max_length=128)
    min_success: int = Field(ge=1, strict=True)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=160)
    base_version: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=2000)
    add: list[Node] = Field(default_factory=list, max_length=128)
    update: list[Node] = Field(default_factory=list, max_length=128)
    cancel: list[str] = Field(default_factory=list, max_length=128)
    coverage: list[Coverage] | None = Field(default=None, max_length=128)
    apply_supplements: list[str] = Field(default_factory=list, max_length=32)


def closure(nodes, changed):
    affected = set(changed)
    while True:
        next_set = affected | {k for k, node in nodes.items() if affected.intersection(node.depends_on)}
        if next_set == affected:
            return sorted(affected)
        affected = next_set


def validate(nodes, *, planning_enabled, delegate_enabled, ptc_enabled, no_code):
    require(len(nodes) <= 128, "contract_violation", "计划最多包含 128 个有效节点")
    sorter = TopologicalSorter()
    for key, node in nodes.items():
        if node.kind == "tool":
            require(planning_enabled, "permission_denied", "纯 PTC 的数据工具须通过沙箱程序调用")
        deps = set(node.depends_on)
        require(len(deps) == len(node.depends_on) and deps <= nodes.keys() and key not in deps,
                "binding_invalid", "依赖必须指向不同且存在的同计划节点")
        require((node.kind == "tool" and node.tool and not node.role_id) or
                (node.kind == "agent" and node.role_id and not node.tool and delegate_enabled) or
                (node.kind == "ptc" and not node.tool and not node.role_id and ptc_enabled),
                "contract_violation", "任务类型与执行模式不匹配")
        require(node.program is None or (node.kind == "ptc" and not no_code),
                "permission_denied", "当前节点不能提交 PTC 程序")
        for binding in node.arguments.values():
            if isinstance(binding, dict) and "from" in binding:
                require(isinstance(binding["from"], str) and binding["from"] in deps and
                        set(binding) == {"from", "port"} and binding["port"] == "result",
                        "binding_invalid", "数据绑定须引用直接前驱的 result 端口")
        sorter.add(key, *deps)
    try:
        list(sorter.static_order())
    except CycleError as exc:
        raise DomainError("dag_cycle", "任务图包含循环依赖") from exc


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


