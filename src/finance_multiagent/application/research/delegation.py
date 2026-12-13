"""Register a delegation under the same lock used for planning and execution."""
from finance_multiagent.application.compat.profiles import profile_for_plan

from pydantic import ValidationError
from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.subagents import SubagentDispatch
from finance_multiagent.infrastructure.persistence.models.subagents import SubagentInstance
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import planning as graph
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import roles as roles
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.ownership import TASK_OWNER
from finance_multiagent.harness.runtime.tasks import TERMINAL
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest






def planner_scope(session, owner):
    require(TASK_OWNER.get() is None, "permission_denied", "仅主 Agent 可以委派和登记等待")
    plan, run = root.guard(session, owner)
    require(profile_for_plan(plan).delegate and not plan.pause_requested,
            "permission_denied", "当前角色未启用委派能力")
    return plan, run


def material(session, plan, reference):
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    require(isinstance(reference, str), "contract_violation", "冻结引用格式无效")
    kind = reference.split("_", 1)[0]
    model = {"art":Artifact,"file":File,"prv":ProvenanceRecord,"ev":EvidenceItem}.get(kind)
    require(model, "contract_violation", "仅接受产物、附件或证据引用")
    try:
        row = session.get(model, decode_id(kind, reference), populate_existing=True)
    except (ValueError, AttributeError) as exc:
        raise DomainError("contract_violation", "冻结引用格式无效") from exc
    require(row and row.workspace_id == plan.workspace_id, "not_found", "研究材料不可访问")
    if kind == "file":
        attached = next((item for item in plan.inputs.get("attachments", [])
                         if isinstance(item, dict) and item.get("file_id") == reference), None)
        require(attached and attached.get("sha256") == row.sha256,
                "not_found", "研究材料不可访问")
    else:
        from finance_multiagent.application.delivery.results.service import evidence_scope
        same_plan = row.plan_id == plan.id or (kind in {"prv", "ev"} and evidence_scope(session, plan, row.plan_id, reference))
        require(same_plan and (kind != "prv" or row.status == "ok"),
                "not_found", "研究材料不可访问")
        from finance_multiagent.application.provenance.evidence import require_access
        from finance_multiagent.application.provenance.evidence import require_artifact_access
        if kind=="prv":
            require_access(session,row.id)
        elif kind=="ev":
            if row.provenance_id:
                require_access(session,row.provenance_id)
        else:
            require_artifact_access(session,row)
    return kind, row


def registration(session, task):
    return session.scalar(select(SubagentDispatch).where(SubagentDispatch.task_id == task.id,
                                                           SubagentDispatch.task_version == task.task_version))


def dispatch(session, owner, raw, *, request_id):
    plan, run = planner_scope(session, owner)
    require(isinstance(request_id, str) and 0 < len(request_id) <= 160, "contract_violation", "缺少派发调用身份")
    try:
        payload = Dispatch.model_validate(raw)
    except ValidationError as exc:
        raise DomainError("contract_violation", "派发参数不符合约定") from exc
    require(not (payload.task_id and payload.task_key), "contract_violation", "只能指定一种任务标识")
    signature = digest(payload.model_dump(mode="json"))
    prior = session.scalar(select(SubagentDispatch).where(SubagentDispatch.plan_id == plan.id,
                                                           SubagentDispatch.request_id == request_id))
    if prior is not None:
        require(signature == prior.request_hash, "idempotency_conflict", "派发调用已用于不同输入")
        return dispatch_view(session, prior)
    require(payload.base_version == plan.plan_version, "stale_version", "计划版本已变化",
            {"current_version": plan.plan_version})
    role = roles.active(payload.role_id)
    narrowed = roles.narrow(role, payload.task_grant.model_dump() if payload.task_grant else None)
    for ref in payload.input_refs:
        material(session, plan, ref)

    tasks = graph.rows(session, plan)
    if payload.task_id:
        task = next((task for task in tasks.values() if encode_id("tk", task.id) == payload.task_id), None)
    elif payload.task_key:
        task = tasks.get(payload.task_key)
    else:
        require(payload.goal, "contract_violation", "新建委派须提供任务目标")
        key = "subagent_" + new_uuid().hex
        graph.write_todos(session, owner, {"request_id": "delegate:" + digest(request_id)[7:],
            "base_version": payload.base_version, "reason": "登记子任务",
            "add": [{"key": key, "kind": "agent", "role_id": role.id, "objective": payload.goal}]})
        task = graph.rows(session, plan)[key]
    require(task and task.kind == "agent" and task.brief.get("role_id") == role.id,
            "contract_violation", "任务和预定义角色不匹配")
    require(task.status in {"PENDING", "READY", "WAITING"} and registration(session, task) is None,
            "state_conflict", "该任务版本已有派发或不再接受执行")
    require(not payload.goal or payload.goal == task.brief["objective"],
            "contract_violation", "任务目标须与已批准的计划一致")
    row = SubagentDispatch(id=new_uuid(), workspace_id=plan.workspace_id, plan_id=plan.id,
        task_id=task.id, task_version=task.task_version, requested_by_run_id=run.id,
        role_id=role.id, role_version=role.version, role_fingerprint=role.fingerprint, grant=narrowed,
        request_id=request_id, request_hash=signature, input_refs=list(dict.fromkeys(payload.input_refs)),
        goal=task.brief["objective"], expected_outputs=payload.expected_outputs, created_at=now())
    session.add(row)
    session.flush()
    root.emit(session, plan.id, "agent.dispatched", {"task_id": encode_id("tk", task.id),
                                                     "instance_id": encode_id("ins", row.id), "role_id": role.id})
    return dispatch_view(session, row)


def add_attempt(session, row, run, grant):
    first = session.get(SubagentInstance, row.id)
    instance = SubagentInstance(id=new_uuid() if first else row.id, dispatch_id=row.id,
        workspace_id=row.workspace_id, plan_id=row.plan_id, task_id=row.task_id, task_run_id=run.id,
        parent_plan_run_id=run.plan_run_id, depth=1, effective_grant=grant,
        loaded={"tools": {}, "skills": {}}, created_at=now())
    session.add(instance)
    session.flush()
    return instance


def view(session, row, task, instance=None, run=None):
    from finance_multiagent.application.provenance.evidence import redact_result
    from finance_multiagent.application.provenance.evidence import run_content
    status = task.status if not run or task.current_task_run_id == run.id else run.status.upper()
    if not instance and task.task_version != row.task_version:
        status = "SUPERSEDED"
    goal = redact_result(session, row.goal, dependencies=row.input_refs, workspace=row.workspace_id)
    if run and isinstance(goal, str):
        goal = run_content(session, run, goal)
    return {"id": encode_id("ins", instance.id if instance else row.id),
        "instance_id": encode_id("ins", instance.id if instance else row.id), "task_id": encode_id("tk", task.id),
        "task_version": row.task_version, "task_key": task.brief.get("logical_key", task.task_key),
        "run_id": encode_id("tr", run.id) if run else None, "role_id": row.role_id, "role_version": row.role_version,
        "role_fingerprint": row.role_fingerprint, "goal": goal if isinstance(goal, str) else "研究材料受限", "depth": 1,
        "status": status, "waiting_reason": task.waiting_reason if status == "WAITING" else None,
        "result": run_content(session, run, (run.output_ports or {}).get("result")) if run else None}


def dispatch_view(session, row):
    # The receipt keeps the initially reserved identity; later attempts are separate entries.
    instance = session.get(SubagentInstance, row.id)
    run = session.get(TaskRun, instance.task_run_id) if instance else None
    return view(session, row, session.get(Task, row.task_id), instance, run)


def instances(session, plan_id):
    rows = list(session.scalars(select(SubagentDispatch).where(SubagentDispatch.plan_id == plan_id)
                               .order_by(SubagentDispatch.created_at, SubagentDispatch.id)))
    attempts = {}
    for item in session.scalars(select(SubagentInstance).where(SubagentInstance.plan_id == plan_id)
                                .order_by(SubagentInstance.created_at, SubagentInstance.id)):
        attempts.setdefault(item.dispatch_id, []).append(item)
    tasks = {task.id: task for task in session.scalars(select(Task).where(
        Task.id.in_({row.task_id for row in rows})))} if rows else {}
    run_ids = {item.task_run_id for entries in attempts.values() for item in entries}
    runs = {run.id: run for run in session.scalars(select(TaskRun).where(TaskRun.id.in_(run_ids)))} if run_ids else {}
    items = []
    for row in rows:
        task = tasks[row.task_id]
        if row.id not in attempts:
            items.append(view(session, row, task))
        else:
            items.extend(view(session, row, task, item, runs.get(item.task_run_id)) for item in attempts[row.id])
    return items


def detail(session, row, instance):
    task = session.get(Task, row.task_id)
    run = session.get(TaskRun, instance.task_run_id) if instance else None
    calls = session.scalars(select(ToolInvocation).where(
        ToolInvocation.plan_id == row.plan_id, ToolInvocation.task_run_id == run.id
    ).order_by(ToolInvocation.created_at, ToolInvocation.id)) if run else ()
    return {**view(session, row, task, instance, run),
            "requested_grant": row.grant,
            "effective_grant": instance.effective_grant if instance else None,
            "loaded": instance.loaded if instance else None,
            "calls": [{"id": str(call.id), "tool": call.tool, "status": call.status,
                       "provenance_ids": call.provenance_ids} for call in calls]}


def wait(session, owner, raw):
    plan, _ = planner_scope(session, owner)
    try:
        payload = Wait.model_validate(raw)
    except ValidationError as exc:
        raise DomainError("contract_violation", "等待参数不符合约定") from exc
    tasks = graph.rows(session, plan)
    by_id = {encode_id("tk", task.id): task for task in tasks.values()}
    require(set(payload.task_ids) <= by_id.keys(), "not_found", "等待任务不在本计划的有效图中")
    targets = {ref: by_id[ref] for ref in dict.fromkeys(payload.task_ids)}
    require(all(task.kind == "agent" and registration(session, task) for task in targets.values()),
            "state_conflict", "只能等待已登记派发的子任务")
    statuses = {ref: task.status for ref, task in targets.items()}
    waiting = {ref: task.task_version for ref, task in targets.items()}
    if all(status in TERMINAL for status in statuses.values()):
        if plan.orchestration.get("agent_wait") == waiting:
            plan.orchestration = {**plan.orchestration, "agent_wait": None}
        return {"status": "ready", "tasks": statuses}
    definitions = graph.definitions(session, plan, tasks)
    blocked = set(graph.closure(definitions, {t.brief["logical_key"] for t in targets.values()}))
    independent = any(key not in blocked and task.status in {"PENDING", "READY", "RUNNING"}
                      and (task.kind != "agent" or registration(session, task))
                      and all(tasks[p].status == "SUCCEEDED" for p in definitions[key].depends_on)
                      for key, task in tasks.items())
    if independent:
        if plan.orchestration.get("agent_wait") == waiting:
            plan.orchestration = {**plan.orchestration, "agent_wait": None}
        return {"status": "background", "tasks": statuses}
    if plan.orchestration.get("agent_wait") != waiting:
        plan.orchestration = {**plan.orchestration, "agent_wait": waiting}
        root.emit(session, plan.id, "agent.wait", {"task_ids": list(waiting)})
    return {"status": "waiting", "tasks": statuses}


from finance_multiagent.harness.capabilities.subagent.tools import Dispatch, Wait
