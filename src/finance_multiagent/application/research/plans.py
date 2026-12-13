"""Plan mutations run under the plan row lock, including terminal callbacks."""

from collections import defaultdict
from datetime import date
import re

from sqlalchemy import event as sqlalchemy_event, func, select, update
from sqlalchemy.orm import Session

from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.orchestration import Dependency
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.persistence.models.orchestration import Workflow
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.finance import calculation as pure_calculation
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.shared.clock import now
from finance_multiagent.application.research.direct_plan import build_direct_plan
from finance_multiagent.shared.errors import require
from finance_multiagent.application.research.workflows import capabilities
from finance_multiagent.shared.serialization import digest
from finance_multiagent.harness.capabilities.planning.graph import validate_graph
from finance_multiagent.application.research.workflows import workflow_graph

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
RESETTABLE = {"SUCCEEDED", "FAILED", "WAITING"}


@sqlalchemy_event.listens_for(Session, "after_commit")
def _publish_mirrors(session):
    for thread_id, kind, payload in session.info.pop("plan_mirrors", []):
        publish_thread(thread_id, kind, payload, persistent=True)


@sqlalchemy_event.listens_for(Session, "after_rollback")
def _discard_mirrors(session):
    session.info.pop("plan_mirrors", None)


def task_rows(session, plan):
    return list(session.scalars(select(Task).where(Task.plan_id == plan.id).order_by(Task.created_at, Task.id)))


def edges(session, plan):
    return list(session.scalars(select(Dependency).where(Dependency.plan_id == plan.id, Dependency.active.is_(True))))


def locked(session, ident):
    return session.get(Plan, ident, with_for_update=True, populate_existing=True)


def blocking_task_ids(session, rows):
    blocked = {task.id for task in rows if task.status == "WAITING"}
    for task in rows:
        if task.task_key == "review" and task.current_task_run_id:
            run = session.get(TaskRun, task.current_task_run_id)
            verdict = (run.output_ports or {}).get("verdict") if run else None
            if isinstance(verdict, dict) and verdict.get("status") == "request_revision":
                blocked.add(task.id)
    return blocked


def upstream_closure(rows, edges_, starts):
    parents = defaultdict(list)
    for edge in edges_:
        parents[edge.to_task_id].append(edge.from_task_id)
    known = {task.id for task in rows}
    seen, todo = set(), [task_id for task_id in starts if task_id in known]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        todo.extend(parents[current])
    return seen


def downstream_closure(full, rows, starts):
    children = defaultdict(list)
    for spec in full:
        for parent in spec.get("deps", []):
            children[parent].append(spec["task_key"])
    by_id = {task.id: task.task_key for task in rows}
    seen, todo = set(), [by_id[task_id] for task_id in starts if task_id in by_id]
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        todo.extend(children[key])
    return seen


def invalidate(session, plan, rows, ids, stamp):
    for task in rows:
        if task.id not in ids or task.status not in RESETTABLE:
            continue
        if task.current_task_run_id:
            run = session.get(TaskRun, task.current_task_run_id)
            if run:
                run.superseded_at = stamp
                if run.status == "waiting":
                    run.status, run.ended_at = "cancelled", stamp
        task.status, task.waiting_reason, task.current_task_run_id = "PENDING", None, None
        task.last_error = task.started_at = task.ended_at = None
        task.attempts = 0
        task.updated_at = stamp
    session.execute(
        update(Artifact).where(Artifact.task_id.in_(ids), Artifact.is_current.is_(True))
        .values(is_current=False)
    )
    from finance_multiagent.infrastructure.persistence.models.approvals import Approval

    for approval in session.scalars(select(Approval).where(Approval.task_id.in_(ids), Approval.status == "pending")):
        approval.status, approval.updated_at = "cancelled", stamp
        event(session, plan, "approval.cancelled", {"approval_id": encode_id("apr", approval.id)})


def event(session, plan, kind, fields=None, turn_id=None):
    if getattr(plan, 'runtime_version', 1) == 2:
        from finance_multiagent.application.research.root_state import emit
        payload = dict(fields or {})
        if turn_id:
            payload['origin_turn_id'] = encode_id('tu', turn_id)
        return emit(session, plan.id, kind, payload)
    seq = (session.scalar(select(func.max(PlanEvent.seq)).where(PlanEvent.plan_id == plan.id)) or 0) + 1
    stamp = now()
    fields = {**(fields or {}), "plan_id": encode_id("pl", plan.id), "plan_seq": seq, "ts": stamp.isoformat()}
    if kind == "plan.created":
        from finance_multiagent.infrastructure.events.tracing import carrier
        fields["trace_context"] = carrier()
    thread_seq = None
    if plan.origin_thread_id:
        if turn_id is None:
            origin = session.scalar(
                select(PlanEvent).where(PlanEvent.plan_id == plan.id, PlanEvent.type == "plan.created")
            )
            if origin and origin.payload.get("origin_turn_id"):
                from finance_multiagent.shared.ids import decode_id

                turn_id = decode_id("tu", origin.payload["origin_turn_id"])
        lock_thread(session, plan.origin_thread_id)
        mirrored = append_event(
            session,
            workspace_id=plan.workspace_id,
            thread_id=plan.origin_thread_id,
            turn_id=turn_id,
            event_type=kind,
            fields=fields,
        )
        thread_seq = mirrored["seq"]
        session.info.setdefault("plan_mirrors", []).append((plan.origin_thread_id, kind, mirrored))
    session.add(
        PlanEvent(
            id=new_uuid(),
            workspace_id=plan.workspace_id,
            plan_id=plan.id,
            seq=seq,
            thread_id=plan.origin_thread_id,
            thread_seq=thread_seq,
            type=kind,
            payload=fields,
            created_at=stamp,
        )
    )
    plan.updated_at = stamp
    from finance_multiagent.application.operations.notifications import plan_notice
    plan_notice(session, plan, kind, fields)
    session.flush()


def entry_task(session, plan, spec):
    kind, profile = spec.get("kind"), spec.get("profile")
    require(kind in {"agent", "tool", "gate", "approval", "job"}, "invalid_argument", "未知任务类型")
    require(kind != "job", "not_implemented", "P0 不执行离线作业")
    require(
        kind == "agent" or plan.source == "workflow",
        "workflow_tool_unavailable",
        "内部处理器仅由已登记模板派发",
    )
    skill = spec.get("skill")
    binding = None
    if kind == "agent":
        capabilities(profile, spec.get("tool_grant"))
        require(profile == "leader" or skill, "skill_selection_invalid", "研究画像须绑定技能")
        if skill:
            binding = skills.bind(
                session,
                skill,
                profile=profile,
                mode=plan.source,
                fingerprint=(
                    plan.template_bundle_ref["fingerprint"]
                    if skill == "report_comment" and plan.template_bundle_ref
                    else spec.get("fingerprint")
                ),
                pinned=spec.get("pinned_references", []),
                budget=spec.get("reference_budget", 3),
            )
    stamp = now()
    brief = spec.get("brief") or {"objective": spec["task_key"]}
    require(
        isinstance(brief, dict) and isinstance(spec.get("outputs_spec", {}), dict),
        "invalid_argument",
        "任务说明和输出契约必须是对象",
    )
    from finance_multiagent.application.delivery.reports.reports import HANDLER_VERSIONS

    versions = (
        {spec["task_key"]: HANDLER_VERSIONS[spec["task_key"]]}
        if kind != "agent" and spec["task_key"] in HANDLER_VERSIONS
        else None
    )
    return Task(
        workflow_tool_versions=versions,
        id=new_uuid(),
        workspace_id=plan.workspace_id,
        plan_id=plan.id,
        task_key=spec["task_key"],
        kind=kind,
        profile=profile,
        skill_binding=binding,
        tool_grant=spec.get("tool_grant"),
        brief=brief,
        outputs_spec=spec.get("outputs_spec", {}),
        input_bindings=spec.get("input_bindings", {}),
        status="PENDING",
        attempts=0,
        max_attempts=3,
        created_at=stamp,
        updated_at=stamp,
    )


def validate_inputs(source, inputs, *, chat_literals=False):
    require(isinstance(inputs, dict), "invalid_argument", "计划输入必须为对象")
    mode = inputs.get("direct_mode", "research")
    require(mode in ("research", pure_calculation.MODE), "validation_failed", "未知 Direct 子模式")
    require(not {"calculation_receipt", "calculation_source"}.intersection(inputs),
            "validation_failed", "计算来源和回执由服务端生成")
    if mode == pure_calculation.MODE:
        require(source == "direct", "execution_mode_forbidden", "纯计算仅适用于 Direct")
        if not chat_literals:
            pure_calculation.validate_spec(inputs.get("calculation"))
    else:
        require("calculation" not in inputs, "validation_failed", "纯计算须显式选择 direct_mode")
    if "focus" in inputs:
        require(isinstance(inputs["focus"], str), "validation_failed", "focus 须为计划级研究重点文本")
    if source == "workflow":
        ticker = inputs.get("ticker")
        require(
            isinstance(ticker, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", ticker),
            "validation_failed",
            "ticker 必须是有效证券代码",
        )
        try:
            as_of = inputs["as_of"]
            if date.fromisoformat(as_of).isoformat() != as_of:
                raise ValueError("noncanonical date")
        except (KeyError, ValueError, TypeError):
            raise DomainError("validation_failed", "as_of 必须是有效研究日期，格式为 YYYY-MM-DD") from None


def create(session, body, *, turn_id=None):
    from finance_multiagent.application.operations.release import require_admission

    user = current_user(session)
    ws = owned_workspace(session, user, body.get("workspace_id"))
    require(ws.status == "active", "conflict", "工作区已归档")
    source, inputs, why = body.get("source"), body.get("inputs"), body.get("mode_rationale")
    require(source in {"direct", "delegated", "workflow"}, "execution_mode_invalid", "选择有效的执行模式")
    require(
        isinstance(why, str) and why.strip(),
        "invalid_argument",
        "必须提供输入及模式理由",
    )
    validate_inputs(source, inputs, chat_literals=turn_id is not None)
    origin = None
    if body.get("origin_thread_id"):
        from finance_multiagent.application.accounts.access import parse_id

        thread = session.get(Thread, parse_id("th", body["origin_thread_id"]))
        require(thread and thread.workspace_id == ws.id, "not_found", "来源线程不属于该工作区")
        origin = thread.id
    turn = session.get(Turn, turn_id) if turn_id else None
    turn_matches = turn is not None and turn.thread_id == origin and turn.workspace_id == ws.id
    require_admission(session, turn=turn if turn_matches else None)
    if inputs.get("direct_mode") == pure_calculation.MODE:
        require(not body.get("skill_refs"), "execution_mode_forbidden", "纯计算使用内置运算，不能绑定研究技能")
        require(not turn_id or turn_matches,
                "validation_failed", "缺少本次任务所属的原始用户消息")
        inputs = pure_calculation.freeze_inputs(inputs, actor=encode_id("us", user.id), turn=turn)
    ref = skills.selection(session, body.get("skill_refs"))
    require(
        not ref or ref["kind"] != "delivery" or source == "workflow",
        "execution_mode_forbidden",
        "交付技能必须使用 Workflow",
    )
    policy = body.get("completion_policy") or {"mode": "acceptance" if source == "delegated" else "all_tasks"}
    require(
        isinstance(policy, dict)
        and policy.get("mode") == ("acceptance" if source == "delegated" else "all_tasks")
        and policy.get("on_unsatisfied", "wait") in {"wait", "fail"}
        and isinstance(policy.get("required_criteria", []), list),
        "validation_failed",
        "完成策略与执行模式不匹配",
    )
    snapshot = template_ref = root_spec = None
    require(
        all(isinstance(c, str) for c in policy.get("required_criteria", [])),
        "validation_failed",
        "验收标准名必须是字符串",
    )
    activated = body.get("activated_optional_task_keys") or []
    if source == "workflow":
        require(
            body.get("template") == "report_comment" and "tasks" not in body,
            "mandatory_node_missing",
            "请选择已登记模板",
        )
        require(not ref or ref["name"] == "report_comment", "skill_template_mismatch", "技能与模板不匹配")
        template_ref = ref or skills.bind(session, "report_comment")
        template = session.scalar(
            select(Workflow).where(
                Workflow.skill_name == "report_comment",
                Workflow.skill_fingerprint == template_ref["fingerprint"],
            )
        )
        require(template, "skill_bundle_unavailable", "模板版本不可用")
        snapshot = template.parsed
        specs = workflow_graph(snapshot, activated)
    elif source == "direct":
        require("tasks" not in body and not activated, "direct_task_invalid", "Direct 不接受外部任务图")
        _, spec = build_direct_plan(
            rationale=why, inputs=inputs, tasks=body.get("tasks"), template=body.get("template")
        )
        if ref:
            spec.update(skill=ref["name"], fingerprint=ref["fingerprint"])
        root_spec = {**spec, 'initiator_id': str(user.id), 'skill_binding': skills.bind(session, ref['name'],
            profile='leader', mode='direct', fingerprint=ref['fingerprint']) if ref else None}
        specs = []
    else:
        require(not body.get("template") and not activated, "execution_mode_forbidden", "Delegated 不接受模板")
        specs = body.get("tasks")
    if source != 'direct':
        validate_graph(specs)
    stamp = now()
    plan = Plan(
        runtime_version=2 if source == 'direct' else 1,
        execution_status='PENDING' if source == 'direct' else None,
        root_spec=root_spec,
        id=new_uuid(),
        workspace_id=ws.id,
        origin_thread_id=origin,
        source=source,
        mode_rationale=why,
        status="planned",
        title=str(body.get("title") or inputs.get("question") or inputs.get("ticker") or why)[:160],
        inputs=inputs,
        completion_policy=policy,
        requested_skill_refs=body.get("skill_refs"),
        template_name=body.get("template"),
        template_snapshot=snapshot,
        template_bundle_ref=template_ref,
        template_snapshot_hash=digest(snapshot) if snapshot else None,
        activated_optional_task_keys=activated,
        created_by="agent:leader" if turn_id else "user:" + encode_id("us", ws.owner_id),
        created_at=stamp,
        updated_at=stamp,
    )
    session.add(plan)
    session.flush()
    if source == 'direct':
        from finance_multiagent.infrastructure.persistence.execution_budget import configure
        from finance_multiagent.application.research.budget import configured_policy
        configure(session, plan.id, configured_policy(ws))
    tasks = {spec["task_key"]: entry_task(session, plan, spec) for spec in specs}
    session.add_all(tasks.values())
    session.flush()
    for spec in specs:
        for parent in spec.get("deps", []):
            session.add(
                Dependency(
                    plan_id=plan.id, from_task_id=tasks[parent].id, to_task_id=tasks[spec["task_key"]].id
                )
            )
    if source == "delegated":
        evaluator = tasks.get(body.get("evaluator_task_key"))
        require(
            evaluator and "verdict" in evaluator.outputs_spec,
            "delegated_graph_invalid",
            "必须显式指定具有 verdict 端口的验收节点",
        )
        plan.evaluator_task_id = evaluator.id
    event(session, plan, "execution.mode.selected", {"mode": source, "rationale": why}, turn_id)
    event(
        session,
        plan,
        "plan.created",
        {
            "source": source,
            "template": plan.template_name,
            "origin_turn_id": encode_id("tu", turn_id) if turn_id else None,
        },
        turn_id,
    )
    return plan


def cancel(session, plan, reason):
    if getattr(plan, 'runtime_version', 1) == 2:
        from finance_multiagent.application.research.root_state import cancel as cancel_root
        return cancel_root(session, plan.id, reason)
    require(plan.status not in {"succeeded", "failed", "cancelled"}, "plan_state_invalid", "计划已经结束")
    for task in task_rows(session, plan):
        if task.status in TERMINAL:
            continue
        previous = task.status
        stamp = now()
        task.status, task.waiting_reason, task.ended_at = "CANCELLED", None, stamp
        if task.current_task_run_id:
            run = session.get(TaskRun, task.current_task_run_id)
            if run and run.status in {"running", "waiting"}:
                run.status, run.ended_at, run.lease_expires_at = "cancelled", stamp, None
        event(
            session,
            plan,
            "task.cancelled",
            {
                "task_id": encode_id("tk", task.id),
                "previous_status": previous,
                "had_started": task.started_at is not None,
            },
        )
    from finance_multiagent.infrastructure.persistence.models.approvals import Approval

    for a in session.scalars(select(Approval).where(Approval.plan_id == plan.id, Approval.status == "pending")):
        a.status, a.updated_at = "cancelled", now()
        event(session, plan, "approval.cancelled", {"approval_id": encode_id("apr", a.id)})
    plan.status, plan.waiting_reason, plan.ended_at = "cancelled", None, now()
    event(session, plan, "plan.cancelled", {"reason": reason})


def revise(session, plan, target, body):
    require(getattr(plan, 'runtime_version', 1) != 2, 'not_implemented', '根执行的动态重规划由 Planning 编排入口提供')
    require(
        plan.status == "waiting" and plan.waiting_reason == "needs_attention",
        "plan_not_waiting",
        "当前不可修订",
    )
    require(target.kind == "agent" and target.profile != "review", "task_not_revisable", "选择上游内容任务")
    require(
        isinstance(body.get("feedback"), str) and body["feedback"].strip(), "invalid_argument", "需要修订意见"
    )
    patch = body.get("inputs_patch", {})
    require(isinstance(patch, dict), "invalid_argument", "inputs_patch 必须为对象")
    require(not {"direct_mode", "calculation", "calculation_source", "calculation_receipt"}.intersection(patch),
            "validation_failed", "不能通过修订切换计算模式或覆盖已核验的计算凭据")
    inputs = {**plan.inputs, **patch}
    validate_inputs(plan.source, {k: v for k, v in inputs.items() if k != "calculation_source"})
    require(target.revision_count < 3, "revision_limit_reached", "任务修订次数已达上限")
    rows = task_rows(session, plan)
    blocking = blocking_task_ids(session, rows)
    require(blocking, "plan_state_invalid", "没有可定位的阻断节点")
    require(target.status == "SUCCEEDED", "task_not_revisable", "仅已完成任务可修订")
    require(
        target.id in upstream_closure(rows, edges(session, plan), blocking),
        "task_not_revisable",
        "所选任务不在阻断节点上游",
    )
    if inputs != plan.inputs:
        # Every agent sees Plan.inputs, even when a field is not listed as a named port.
        invalid = {task.id for task in rows}
    else:
        children = defaultdict(list)
        for edge in edges(session, plan):
            children[edge.from_task_id].append(edge.to_task_id)
        invalid, todo = set(), [target.id]
        while todo:
            parent = todo.pop()
            if parent not in invalid:
                invalid.add(parent)
                todo.extend(children[parent])
    require(
        not any(t.id in invalid and t.status == "RUNNING" for t in rows),
        "revision_in_progress",
        "失效范围内仍有运行中任务",
    )
    stamp = now()
    invalidate(session, plan, rows, invalid, stamp)
    target.status = "READY"
    target.updated_at = stamp
    target.brief = {**target.brief, "revision_feedback": body["feedback"]}
    target.revision_count += 1
    plan.plan_version += 1
    plan.inputs = inputs
    plan.status, plan.waiting_reason = "running", None
    plan.ended_at = plan.completion_verdict = None
    ids = sorted(encode_id("tk", i) for i in invalid)
    result = {
        "target_task_id": encode_id("tk", target.id),
        "invalidated_task_ids": ids,
        "plan_version": plan.plan_version,
        "status": "running",
        "plan_id": encode_id("pl", plan.id),
    }
    event(session, plan, "task.revised", {**result, "feedback": body["feedback"]})
    return result


def append_research(session, plan, body):
    require(getattr(plan, 'runtime_version', 1) != 2, 'not_implemented', '根执行的动态建图由 Planning 编排入口提供')
    specs = body.get("tasks")
    require(
        isinstance(specs, list) and 1 <= len(specs) <= 3 and all(isinstance(s, dict) for s in specs),
        "append_limit_reached",
        "一次追加 1 至 3 个任务",
    )
    existing = task_rows(session, plan)
    rows = {t.task_key: t for t in existing}
    old_edges = {(e.from_task_id, e.to_task_id) for e in edges(session, plan)}
    by_id = {t.id: t.task_key for t in existing}
    old_edge_keys = {
        (by_id[source], by_id[target])
        for source, target in old_edges
        if source in by_id and target in by_id
    }
    new_keys = [s.get("task_key") for s in specs]
    require(all(isinstance(k, str) for k in new_keys), "invalid_argument", "缺少 task_key")
    require(not set(new_keys).intersection(rows), "optional_task_already_active", "已有同名节点")
    evaluator = None
    if plan.source == "workflow":
        require(plan.status in {"planned", "running", "waiting"}, "plan_state_invalid", "计划已结束")
        require(not plan.pause_requested, "plan_state_invalid", "计划正在暂停")
        require(
            not (plan.status == "waiting" and plan.waiting_reason in {"approval", "paused"}),
            "plan_state_invalid",
            "审批等待中不可追加研究",
        )
        activated = plan.activated_optional_task_keys + new_keys
        full = workflow_graph(plan.template_snapshot, activated)
    else:
        require(plan.source == "delegated", "append_not_allowed", "Direct 不支持追加研究")
        require(
            plan.status == "waiting" and plan.waiting_reason == "completion_unsatisfied",
            "plan_not_waiting",
            "仅验收未满足时可追加",
        )
        evaluator = body.get("evaluator")
        require(
            isinstance(evaluator, dict) and "verdict" in evaluator.get("outputs_spec", {}),
            "delegated_graph_invalid",
            "追加研究须提供新的验收节点",
        )
        specs = [*specs, evaluator]
        require(all(s.get("kind") == "agent" for s in specs), "append_not_allowed", "追加节点必须是 agent")
        full = [
            {
                "task_key": t.task_key,
                "deps": [k for k, p in rows.items() if (p.id, t.id) in old_edges],
                "input_bindings": t.input_bindings,
                "outputs_spec": t.outputs_spec,
            }
            for t in existing
        ] + specs
        validate_graph(full)
    created = {}
    for spec in full:
        key = spec["task_key"]
        if key not in rows:
            created[key] = entry_task(session, plan, spec)
    require(all(key in rows or key in created for key in new_keys), "optional_task_unknown", "追加节点未生成")
    by_key = {**rows, **created}
    invalid = set()
    for spec in full:
        consumer = by_key[spec["task_key"]]
        for dep in spec.get("deps", []):
            if (dep, spec["task_key"]) in old_edge_keys or spec["task_key"] in created:
                continue
            require(
                consumer.status not in {"RUNNING", "READY", "RETRYING", "CANCELLED"},
                "plan_state_invalid",
                "消费节点已经开始",
            )
            require(
                not (consumer.status == "WAITING" and consumer.waiting_reason == "approval"),
                "plan_state_invalid",
                "审批等待中不可追加研究",
            )
            if consumer.status in RESETTABLE:
                invalid.add(consumer.id)
    if invalid:
        invalid_keys = downstream_closure(full, existing, invalid)
        invalid = {by_key[key].id for key in invalid_keys if key in by_key}
        require(
            not any(t.id in invalid and t.status in {"RUNNING", "CANCELLED"} for t in existing),
            "plan_state_invalid",
            "失效范围内仍有运行中或已取消任务",
        )
    stamp = now()
    if plan.source == "workflow":
        plan.activated_optional_task_keys = activated
    for task in created.values():
        session.add(task)
    for spec in full:
        task = by_key[spec["task_key"]]
        for dep in spec.get("deps", []):
            pair = by_key[dep].id, task.id
            if pair not in old_edges:
                session.add(Dependency(plan_id=plan.id, from_task_id=pair[0], to_task_id=pair[1]))
        task.input_bindings = spec.get("input_bindings", {})
    session.flush()
    if invalid:
        invalidate(session, plan, existing, invalid, stamp)
    if evaluator:
        plan.evaluator_task_id = by_key[evaluator["task_key"]].id
    if plan.status == "waiting":
        plan.status, plan.waiting_reason, plan.ended_at = "running", None, None
        plan.completion_verdict = None
    plan.plan_version += 1
    result = {
        "activated_task_keys": new_keys,
        "invalidated_task_ids": sorted(encode_id("tk", task_id) for task_id in invalid),
        "plan_version": plan.plan_version,
        "status": plan.status,
    }
    event(session, plan, "plan.revised", result)
    return result
