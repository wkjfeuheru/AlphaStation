"""Validate and apply the Planner's graph changes under the research row lock."""
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from finance_multiagent.db.models import Task
from finance_multiagent.db.orchestration import Dependency
from finance_multiagent.db.planning import PlanChange, Supplement
from ..core.domain import DomainError
from ..core.ids import new_uuid
from finance_multiagent.services import root_execution as root
from ..core.clock import now
from finance_multiagent.services.execution_state import TERMINAL, check_transition
from finance_multiagent.services.sandbox_contract import Program
from finance_multiagent.services.task_graph import digest, require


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


def rows(session, plan):
    tasks = list(session.scalars(select(Task).where(Task.plan_id == plan.id)))
    replaced = {t.replaces_task_id for t in tasks if t.replaces_task_id}
    return {t.brief.get("logical_key", t.task_key): t for t in tasks if t.id not in replaced}


def active_edges(session, plan):
    return list(session.scalars(select(Dependency).where(Dependency.plan_id == plan.id, Dependency.active)))


def definitions(session, plan, tasks):
    by_id = {t.id: key for key, t in tasks.items()}
    parents = {key: [] for key in tasks}
    for edge in active_edges(session, plan):
        if edge.to_task_id in by_id and edge.from_task_id in by_id:
            parents[by_id[edge.to_task_id]].append(by_id[edge.from_task_id])
    return {key: Node(key=key, kind=t.kind, tool=t.brief.get("tool"), role_id=t.brief.get('role_id'), objective=t.brief["objective"],
                      program=t.brief.get("program"), arguments=t.brief.get("arguments", {}), depends_on=sorted(parents[key]))
            for key, t in tasks.items()}


def require_host_tool_mode(plan):
    require(plan.execution_mode != "ptc", "permission_denied", "纯 PTC 的数据工具须通过沙箱程序调用")


def validate(nodes, plan):
    require(len(nodes) <= 128, "contract_violation", "计划最多包含 128 个有效节点")
    sorter = TopologicalSorter()
    for key, node in nodes.items():
        if node.kind == "tool":
            require_host_tool_mode(plan)
        deps = set(node.depends_on)
        require(len(deps) == len(node.depends_on) and deps <= nodes.keys() and key not in deps,
                "binding_invalid", "依赖必须指向不同且存在的同计划节点")
        require((node.kind == "tool" and node.tool and not node.role_id) or
                (node.kind == "agent" and node.role_id and not node.tool and plan.execution_mode in {"planning", "hybrid"}) or
                (node.kind == "ptc" and not node.tool and not node.role_id and plan.execution_mode in {"ptc", "hybrid"}),
                "contract_violation", "任务类型与执行模式不匹配")
        require(node.program is None or (node.kind == "ptc" and not plan.orchestration["constraints"].get("no_code")),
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


def closure(nodes, changed):
    affected = set(changed)
    while True:
        next_set = affected | {k for k, node in nodes.items() if affected.intersection(node.depends_on)}
        if next_set == affected:
            return sorted(affected)
        affected = next_set


def transition(session, task, state, reason=None):
    if task.status == state:
        if state != "WAITING" or task.waiting_reason == reason:
            return
    else:
        check_transition(task.status, state)
    task.status, task.updated_at = state, now()
    task.waiting_reason = reason if state == "WAITING" else None
    if state in TERMINAL:
        task.ended_at = task.updated_at
    session.flush()
    if state == "WAITING" and reason in {"quota_exceeded", "budget_exceeded"}:
        from ..governance.execution_budget import pending_extension
        pending_extension(session, root.locked(session, task.plan_id))
    root.emit(session, task.plan_id, "task." + state.lower(), {
        "task_id": str(task.id), "task_version": task.task_version,
        "task_key": task.brief.get("logical_key", task.task_key), "reason": reason,
    })


def cancel_branch(session, plan_id, task_id, *, reason):
    plan = root.locked(session, plan_id)
    task = session.get(Task, task_id)
    require(task and task.plan_id == plan.id, "not_found", "任务不存在")
    if task.status in TERMINAL or task.status == "CANCELLING":
        return task
    in_flight = task.status == "RUNNING"
    from finance_multiagent.services.branch_runtime import unresolved
    needs_settlement = in_flight or bool(unresolved(session, task))
    transition(session, task, "CANCELLING", reason)
    if not needs_settlement:
        from finance_multiagent.db.sandbox import SandboxExecution
        from finance_multiagent.services.sandbox_store import change
        for entry in session.scalars(select(SandboxExecution).where(SandboxExecution.task_id == task.id,
                                                                     SandboxExecution.status == "queued")):
            change(session, entry, "cancelled", "sandbox_cancelled")
        transition(session, task, "CANCELLED", reason)
    return task


def _set_node(task, node, tasks):
    task.brief = {"logical_key": node.key, "objective": node.objective, "tool": node.tool,
                  "role_id": node.role_id, "arguments": node.arguments}
    if node.program:
        task.brief = {**task.brief, "program": node.program.model_dump(mode="json")}
    task.kind = node.kind
    task.input_bindings = {
        arg: {"producer_task_id": str(tasks[value["from"]].id),
              "producer_version": tasks[value["from"]].task_version, "output_port": value["port"]}
        for arg, value in node.arguments.items() if isinstance(value, dict) and "from" in value
    }


def _replace_edges(session, plan, nodes, tasks):
    existing = {(e.from_task_id, e.to_task_id): e for e in active_edges(session, plan)}
    desired = {(tasks[parent].id, tasks[key].id): (tasks[parent].task_version, tasks[key].task_version)
               for key, node in nodes.items() for parent in node.depends_on}
    for pair, edge in existing.items():
        if desired.get(pair) != (edge.from_task_version, edge.to_task_version):
            edge.active = False
    session.flush()
    for pair, versions in desired.items():
        if pair not in existing or not existing[pair].active:
            session.add(Dependency(plan_id=plan.id, from_task_id=pair[0], to_task_id=pair[1],
                                   plan_version=plan.plan_version, from_task_version=versions[0],
                                   to_task_version=versions[1]))


def write_todos(session, owner, payload, *, authorize=None):
    try:
        edit = Edit.model_validate(payload)
    except ValidationError as exc:
        raise DomainError("contract_violation", "计划变更字段无效",
                          {"fields": [list(e["loc"]) for e in exc.errors()]}) from exc
    plan, run = root.guard(session, owner)
    require(plan.execution_mode in {"planning", "ptc", "hybrid"} and not plan.pause_requested,
            "state_conflict", "当前状态不可修改任务图")
    command = edit.model_dump(mode="json")
    for entry, node in zip(command["add"] + command["update"], edit.add + edit.update, strict=True):
        if node.program:
            entry["program"] = node.program.fingerprint_fields()
        else:
            entry.pop("program")
    signature = digest(command)
    prior = session.get(PlanChange, (plan.id, edit.request_id))
    if prior:
        require(prior.command_hash == signature, "idempotency_conflict", "请求标识已经用于另一项变更")
        return prior.outcome
    staged = plan.orchestration.get('pending_edit')
    if staged:
        require(staged['payload']['request_id'] == edit.request_id, 'state_conflict', '已有等待取消结算的计划变更')
        require(staged['hash'] == signature, 'idempotency_conflict', '请求标识已经用于另一项变更')
    require(edit.base_version == plan.plan_version, "stale_version", "计划版本已变更",
            {"current_version": plan.plan_version})
    tasks = rows(session, plan)
    old_nodes = definitions(session, plan, tasks)
    nodes = dict(old_nodes)
    keys = [n.key for n in [*edit.add, *edit.update]]
    require(len(keys) == len(set(keys)) and not set(keys).intersection(edit.cancel),
            "contract_violation", "一项变更不得重复操作同一任务")
    require(not (set(n.key for n in edit.add) & tasks.keys()) and
            set(n.key for n in edit.update) | set(edit.cancel) <= tasks.keys(),
            "contract_violation", "新增或修改任务标识无效")
    for node in [*edit.add, *edit.update]:
        if authorize and node.kind in {"tool","ptc"}:
            authorize(session, plan, node)
        nodes[node.key] = node
    validate(nodes, plan)
    coverage = edit.coverage
    if coverage is not None:
        authorized_groups = plan.orchestration['constraints'].get('coverage', [])
        require([g.model_dump() for g in coverage] == authorized_groups,
                "confirmation_required", "最低覆盖标准必须由用户明确授权")
        require(all(len(set(g.tasks)) == len(g.tasks) and g.min_success <= len(g.tasks)
                    and set(g.tasks) <= nodes.keys() for g in coverage), 'contract_violation', '覆盖组引用或最低数量不合法')
    supplements = list(session.scalars(select(Supplement).where(Supplement.plan_id == plan.id,
                            Supplement.status == "received"))) if edit.apply_supplements else []
    by_ref = {str(s.id): s for s in supplements}
    require(set(edit.apply_supplements) <= by_ref.keys(), "contract_violation", "补充要求未收到或已经处理")
    require(keys or edit.cancel or edit.apply_supplements, "contract_violation", "未提交有效变更")

    changed = {n.key for n in edit.update if n != old_nodes[n.key]}
    affected = closure(nodes, changed)
    busy = [key for key in affected if key in tasks and tasks[key].status in {"RUNNING", "CANCELLING", "RECOVERING"}]
    if busy:
        for key in busy:
            cancel_branch(session, plan.id, tasks[key].id, reason="计划变更，停止使用旧输入")
        if not staged:
            plan.orchestration = {**plan.orchestration, 'pending_edit': {'hash': signature, 'payload': command}}
            root.emit(session, plan.id, 'plan.change_waiting', {'request_id': edit.request_id, 'affected': affected})
        return {"status": "waiting_for_cancellation", "plan_version": plan.plan_version, "affected": affected}

    if affected:
        from ..governance import execution_budget
        charge_id = f'graph-edit:{edit.request_id}'
        execution_budget.hold(session, plan.id, 'recoveries', charge_id, 1)
        execution_budget.settle(session, plan.id, 'recoveries', charge_id, 1)
    plan.plan_version += 1
    if staged:
        plan.orchestration = {**plan.orchestration, 'pending_edit': None}
    if coverage is not None:
        plan.completion_policy = {'schema_version': 1, 'groups': [g.model_dump() for g in coverage]}
    changed_keys = sorted(set(affected) | {node.key for node in edit.add})
    for key in changed_keys:
        old = tasks.get(key)
        if old and old.status not in TERMINAL:
            old.task_version += 1
            if old.status != "PENDING":
                transition(session, old, "PENDING", "输入版本变更")
            continue
        ident = new_uuid()
        stamp = now()
        tasks[key] = Task(id=ident, workspace_id=plan.workspace_id, plan_id=plan.id,
                          task_key=key if old is None else f"{key[:40]}_{ident.hex}", kind=nodes[key].kind,
                          profile=None, brief={}, outputs_spec={"result": "json"}, input_bindings={},
                          status="PENDING", task_version=1, logical_step_id=old.logical_step_id if old else ident,
                          replaces_task_id=old.id if old else None, correction_reason=edit.reason if old else None,
                          attempts=0, max_attempts=3, created_at=stamp, updated_at=stamp)
        session.add(tasks[key])
    for key in changed_keys:
        _set_node(tasks[key], nodes[key], tasks)
    for key in edit.cancel:
        cancel_branch(session, plan.id, tasks[key].id, reason=edit.reason)
    for ref in edit.apply_supplements:
        by_ref[ref].status, by_ref[ref].applied_plan_version = "applied", plan.plan_version
        root.emit(session, plan.id, 'supplement.applied', {'supplement_id': ref, 'plan_version': plan.plan_version})
    if edit.apply_supplements:
        from ..workspace.research_files import attach
        for entry in sorted((file for ref in edit.apply_supplements for file in by_ref[ref].file_refs),
                            key=lambda item:item["file_id"]):
            attach(session,plan,entry["file_id"],expected=entry["sha256"])
    # Keep the active root attempt while handing off the accepted graph version.
    run.expected_plan_version = plan.plan_version
    session.flush()
    _replace_edges(session, plan, nodes, tasks)
    outcome = {"status": "applied", "plan_version": plan.plan_version, "affected": affected, "added": [
        {"key": n.key, "id": str(tasks[n.key].id)} for n in edit.add]}
    session.add(PlanChange(plan_id=plan.id, request_id=edit.request_id, base_version=edit.base_version,
                           new_version=plan.plan_version, command_hash=signature, command=command,
                           outcome=outcome, created_at=now()))
    root.emit(session, plan.id, "plan.changed", outcome)
    return outcome

