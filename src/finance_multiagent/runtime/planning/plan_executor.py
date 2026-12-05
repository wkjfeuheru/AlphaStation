"""Multi-worker DAG scheduling; PostgreSQL holds attempt identity, leases and transitions."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
import hashlib
import json
import logging
from threading import Event, Thread

from sqlalchemy import exists, func, select, text
from finance_multiagent.agent.runtime import TurnCancelled
from finance_multiagent.db.models import Artifact, Plan, Task, TaskRun
from finance_multiagent.db.orchestration import PlanEvent
from finance_multiagent.db.session import session_factory
from ...core.domain import DomainError
from ...core.ids import encode_id, new_uuid
from ...core.infra import bucket_name, object_store
from . import plans
from ..tasks import task_runtime
from ...core.clock import now
from ..tasks.task_graph import digest, plan_input_name, require

log = logging.getLogger(__name__)


def active(plan, task, run):
    return (
        plan.status == "running"
        and task.status == "RUNNING"
        and task.current_task_run_id == run.id
        and run.status == "running"
        and run.lease_expires_at
        and run.lease_expires_at > now()
    )


def settle(session, plan, rows):
    if any(t.status == "RUNNING" for t in rows):
        return
    if plan.pause_requested:
        plan.status, plan.waiting_reason = "waiting", "paused"
    elif any(t.status in {"FAILED", "WAITING"} for t in rows):
        if plan.source == "direct":
            plan.status, plan.waiting_reason, plan.ended_at = "failed", None, now()
        else:
            reason = "approval" if any(t.waiting_reason == "approval" for t in rows) else "needs_attention"
            plan.status, plan.waiting_reason = "waiting", reason
    elif all(t.status == "SUCCEEDED" or degraded_review(t) for t in rows):
        satisfied = True
        if plan.evaluator_task_id:
            evaluator = next((t for t in rows if t.id == plan.evaluator_task_id), None)
            run = (
                session.get(TaskRun, evaluator.current_task_run_id)
                if evaluator is not None and evaluator.current_task_run_id
                else None
            )
            verdict = (run.output_ports or {}).get("verdict") if run is not None else None
            plan.completion_verdict = verdict
            satisfied = (
                isinstance(verdict, dict)
                and verdict.get("satisfied") is True
                and all(
                    verdict.get("criteria", {}).get(c) is True
                    for c in plan.completion_policy.get("required_criteria", [])
                )
            )
        if satisfied:
            plan.status, plan.ended_at = "succeeded", now()
        elif plan.completion_policy.get("on_unsatisfied") == "fail":
            plan.status, plan.ended_at = "failed", now()
        else:
            plan.status, plan.waiting_reason = "waiting", "completion_unsatisfied"
    else:
        return
    plans.event(session, plan, "plan." + plan.status, {"waiting_reason": plan.waiting_reason})


def degraded_review(task):
    return task.task_key == "review" and task.status == "CANCELLED" and task.last_error == "optional_task_degrade"


def inputs_for(plan, task, by_key, session):
    ports, upstream = {}, {}
    require(isinstance(task.input_bindings, dict), "binding_invalid", "无效的输入端口")
    for port, b in task.input_bindings.items():
        require(isinstance(b, dict), "binding_invalid", "输入必须声明绑定类型")
        kind = b.get("kind")
        if kind == "plan_input":
            name = plan_input_name(b)
            require(isinstance(plan.inputs, dict) and name in plan.inputs, "binding_invalid", "缺少计划输入")
            ports[port] = plan.inputs[name]
        elif kind == "literal":
            require("value" in b or "literal" in b, "binding_invalid", "缺少字面值")
            ports[port] = b.get("value", b.get("literal"))
        else:
            parent_key, output_port = b.get("task_key"), b.get("port")
            require(
                kind == "task_output"
                and isinstance(parent_key, str)
                and isinstance(output_port, str)
                and parent_key in by_key,
                "binding_invalid",
                "无效的任务输出绑定",
            )
            parent = by_key[parent_key]
            if task.task_key == "approval" and port == "review_verdict" and degraded_review(parent):
                continue
            run = session.get(TaskRun, parent.current_task_run_id)
            require(
                run and run.status == "succeeded" and isinstance(run.output_ports, dict)
                and output_port in run.output_ports,
                "binding_invalid",
                "前驱没有当前输出",
            )
            ports[port] = run.output_ports[output_port]
            upstream[encode_id("tk", parent.id)] = encode_id("tr", run.id)
    return {"ports": ports, "upstream_runs": upstream}


def input_identity(plan, task, inputs):
    return digest(
        [
            str(plan.id),
            plan.plan_version,
            task.task_key,
            inputs,
            plan.inputs,
            task.skill_binding,
            task.tool_grant,
            plan.template_snapshot_hash,
            *([task.workflow_tool_versions] if getattr(task, "workflow_tool_versions", None) else []),
        ]
    )


def fail(session, plan, task, run, exc):
    stamp = now()
    run.status, run.error, run.ended_at, run.lease_expires_at = "failed", exc.message, stamp, None
    retry = exc.retryable and task.attempts < task.max_attempts
    task.status, task.last_error, task.updated_at = "RETRYING" if retry else "FAILED", exc.code, stamp
    task.ended_at = None if retry else stamp
    if (task.task_key == "review" and task.attempts >= task.max_attempts and exc.retryable
            and plan.template_name == "report_comment" and "review" in plan.activated_optional_task_keys):
        task.status, task.waiting_reason, task.last_error = "WAITING", "needs_attention", "review_runtime_failed"
    plans.event(
        session,
        plan,
        "task_run.failed",
        {
            "task_id": encode_id("tk", task.id),
            "task_run_id": encode_id("tr", run.id),
            "error_code": exc.code,
            "message": exc.message,
            "retryable": retry,
            "attempt": run.attempt,
        },
    )


def dispatch_error(plan, task, error):
    if isinstance(error, DomainError):
        exc = error
    else:
        exc = DomainError("internal_error", "任务执行异常")
        if task.kind == "gate":
            exc = DomainError("gate_runtime_failed", "质量检查运行失败", retryable=True)
        elif task.task_key == "render":
            exc = DomainError("render_failed", "格式转换失败", retryable=True)
    if (
        plan.source == "workflow"
        and task.task_key == "review"
        and exc.code in {"review_verdict_invalid", "output_contract_violation", "internal_error"}
    ):
        return DomainError(exc.code, exc.message, exc.details, retryable=True)
    return exc


def agent_counts(session):
    counts = Counter(
        session.scalars(select(Task.profile).where(Task.status == "RUNNING", Task.kind == "agent"))
    )
    counts["__total__"] = sum(counts.values())
    return counts


def running_plan_count(session):
    return int(session.scalar(select(func.count()).select_from(Plan).where(Plan.status == "running")) or 0)


def slot_available(task, counts, plan_agent_running):
    if task.kind != "agent":
        return True
    return plan_agent_running < 4 and counts["__total__"] < 4 and counts.get(task.profile, 0) < 3


def claim(session, plan, counts):
    rows = plans.task_rows(session, plan)
    parents = defaultdict(list)
    by_id = {t.id: t for t in rows}
    by_key = {t.task_key: t for t in rows}
    for edge in plans.edges(session, plan):
        parents[edge.to_task_id].append(by_id[edge.from_task_id])
    claimed = []
    for task in rows:
        if task.status == "RUNNING":
            run = session.get(TaskRun, task.current_task_run_id)
            if run and run.lease_expires_at and run.lease_expires_at <= now():
                fail(
                    session, plan, task, run, DomainError("lease_expired", "任务执行租约已过期", retryable=True)
                )
    plan_agent_running = sum(1 for t in rows if t.kind == "agent" and t.status == "RUNNING")
    for task in rows:
        if plan.pause_requested or task.status not in {"PENDING", "READY", "RETRYING"}:
            continue
        if (
            task.status == "RETRYING"
            and task.updated_at + timedelta(seconds=2 ** min(task.attempts, 5)) > now()
        ):
            continue
        if not all((p.status == "SUCCEEDED" and p.current_task_run_id) or
                   (task.task_key == "approval" and degraded_review(p)) for p in parents[task.id]):
            continue
        if not slot_available(task, counts, plan_agent_running):
            continue
        try:
            if task.kind != "agent":
                from ...delivery.reports.reports import HANDLER_VERSIONS

                require(
                    task.task_key in HANDLER_VERSIONS
                    and (
                        not task.workflow_tool_versions
                        or task.workflow_tool_versions == {task.task_key: HANDLER_VERSIONS[task.task_key]}
                    ),
                    "workflow_tool_unavailable",
                    "内部处理器版本不可用",
                )
            specs = task_runtime.surface(session, task) if task.kind == "agent" else []
            inputs = inputs_for(plan, task, by_key, session)
        except DomainError as exc:
            task.status, task.last_error, task.ended_at = "FAILED", exc.code, now()
            plans.event(
                session,
                plan,
                "task.failed",
                {"task_id": encode_id("tk", task.id), "error_code": exc.code, **(exc.details or {})},
            )
            continue
        stamp = now()
        last_attempt = session.scalar(select(func.max(TaskRun.attempt)).where(TaskRun.task_id == task.id))
        run = TaskRun(
            id=new_uuid(),
            workspace_id=plan.workspace_id,
            task_id=task.id,
            attempt=(last_attempt or 0) + 1,
            resolved_inputs=inputs,
            input_fingerprint=input_identity(plan, task, inputs),
            tool_surface_hash=task_runtime.tool_hash(task, specs, plan.source)
            if task.kind == "agent"
            else digest([task.kind, task.task_key, plan.template_snapshot_hash]),
            skill_binding=task.skill_binding,
            status="running",
            started_at=stamp,
            created_at=stamp,
            lease_expires_at=stamp + timedelta(seconds=30),
        )
        for old in session.scalars(
            select(TaskRun).where(
                TaskRun.task_id == task.id, TaskRun.superseded_at.is_not(None), TaskRun.superseded_by.is_(None)
            )
        ):
            old.superseded_by = run.id
        session.add(run)
        task.status, task.current_task_run_id = "RUNNING", run.id
        task.attempts += 1
        task.last_error = task.ended_at = task.waiting_reason = None
        task.started_at = task.started_at or stamp
        if task.kind == "agent":
            counts["__total__"] += 1
            counts[task.profile] += 1
            plan_agent_running += 1
        plans.event(
            session,
            plan,
            "task_run.started",
            {
                "task_id": encode_id("tk", task.id),
                "task_run_id": encode_id("tr", run.id),
                "attempt": run.attempt,
            },
        )
        claimed.append((plan.id, task.id, run.id))
    settle(session, plan, rows)
    return claimed


def context(session, ids):
    plan = plans.locked(session, ids[0])
    task = session.get(Task, ids[1], populate_existing=True)
    run = session.get(TaskRun, ids[2], populate_existing=True)
    return plan, task, run


def renew(ids, done, lost):
    while not done.wait(10):
        try:
            with session_factory()() as s:
                p, t, r = context(s, ids)
                if not active(p, t, r):
                    lost.set()
                    return
                if t.kind=="agent" and r.started_at and (now()-r.started_at).total_seconds() >= 600:
                    fail(s,p,t,r,DomainError("upstream_timeout","子任务超过十分钟时限",retryable=True))
                    s.commit()
                    lost.set()
                    return
                r.lease_expires_at = now() + timedelta(seconds=30)
                s.commit()
        except Exception:
            log.exception("Task lease renewal failed")
            lost.set()
            return


def write_artifact(session, plan, task, run, port, value, kind=None, mime="application/json"):
    from finance_multiagent.db.execution import PlanRun
    root_run = isinstance(run, PlanRun)
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    identity = new_uuid()
    key = f"artifacts/{plan.workspace_id.hex}/{identity.hex}.json"
    object_store().put_object(bucket_name(), key, BytesIO(raw), len(raw), content_type=mime)
    logical = f"{task.id.hex}/{port}"
    previous = session.scalar(
        select(Artifact).where(Artifact.logical_id == logical).order_by(Artifact.version.desc()).limit(1)
    )
    if previous and previous.is_current:
        previous.is_current = False
        session.flush()
    row = Artifact(
        id=identity,
        workspace_id=plan.workspace_id,
        plan_id=plan.id,
        thread_id=plan.origin_thread_id,
        task_id=None if root_run else task.id,
        task_run_id=None if root_run else run.id,
        plan_run_id=run.id if root_run else None,
        kind=kind or (port if port in {"facts", "evidence", "analysis"} else "file"),
        logical_id=logical,
        version=previous.version + 1 if previous else 1,
        is_current=True,
        storage_uri="s3://" + bucket_name() + "/" + key,
        mime=mime,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        created_by=task.profile or "system",
        created_at=now(),
    )
    session.add(row)
    return {
        "artifact_id": encode_id("art", row.id),
        "version": row.version,
        "content_hash": "sha256:" + row.sha256,
    }


def dispatch(ids):
    from ...core.telemetry import span
    with session_factory()() as db:
        origin=db.scalar(select(PlanEvent).where(PlanEvent.plan_id==ids[0],PlanEvent.type=="plan.created"))
        parent=origin.payload.get("trace_context") if origin else None
    with span("plan.task",parent,plan_id=str(ids[0]),task_id=str(ids[1]),run_id=str(ids[2])):
        return dispatch_task(ids)


def dispatch_task(ids):
    done, lost = Event(), Event()
    Thread(target=renew, args=(ids, done, lost), daemon=True).start()
    try:
        with session_factory()() as session:
            p, t, r = context(session, ids)
            if not active(p, t, r):
                return
            tasks = {node.task_key: node for node in plans.task_rows(session, p)}
            resolved = inputs_for(p, t, tasks, session)
            require(
                resolved == r.resolved_inputs and input_identity(p, t, resolved) == r.input_fingerprint,
                "input_fingerprint_mismatch",
                "运行输入与领取任务时的快照不一致",
            )
            session.commit()

            def emit(kind, fields):
                with session_factory()() as s:
                    plan, task, run = context(s, ids)
                    if not active(plan, task, run):
                        lost.set()
                        raise TurnCancelled()
                    plans.event(
                        s,
                        plan,
                        kind,
                        {**fields, "task_id": encode_id("tk", task.id), "task_run_id": encode_id("tr", run.id)},
                    )
                    s.commit()

            from ...delivery.reports import report_workflow

            internal = t.kind != "agent"
            suggestions = []
            rendered = None
            if internal:
                if t.task_key == "render":
                    rendered = report_workflow.prepare_render(session, p, r.resolved_inputs["ports"])
            else:
                result = task_runtime.execute(session, p, t, r, lost.is_set, emit)
            session.rollback()
            p, t, r = context(session, ids)
            if not active(p, t, r):
                return
            if internal:
                outputs = report_workflow.run_internal(session, p, t, r, rendered)
                usage, checkpoint, binding, written = {}, None, None, {}
            else:
                outputs, usage, checkpoint, binding, written, *rest = result
                suggestions = rest[0] if rest else []
            if p.source == "workflow" and t.task_key == "review":
                outputs["verdict"] = report_workflow.validate_review(
                    session, p, r.resolved_inputs["ports"]["submitted"], outputs["verdict"],
                )
            for name, (kind, mime, raw) in written.items():
                write_artifact(session, p, t, r, "files/" + name, raw, kind, mime)
            if p.evaluator_task_id == t.id:
                v = outputs.get("verdict")
                require(
                    isinstance(v, dict)
                    and isinstance(v.get("satisfied"), bool)
                    and isinstance(v.get("criteria", {}), dict),
                    "output_contract_violation",
                    "验收 verdict 无效",
                )
            for port, value in [] if internal else list(outputs.items()):
                ref = write_artifact(session, p, t, r, port, value)
                spec = t.outputs_spec.get(port)
                if (
                    port in {"facts", "analysis", "evidence", "report", "model_artifact", "memo"}
                    or spec == "artifact"
                ):
                    outputs[port] = ref
            r.output_ports, r.usage_json, r.checkpoint_id, r.skill_binding = outputs, usage, checkpoint, binding
            r.status, r.lease_expires_at, r.ended_at = "succeeded", None, now()
            t.status, t.ended_at = "SUCCEEDED", r.ended_at
            waiting = internal and (
                t.kind == "approval" or (t.kind == "gate" and not outputs["qc_verdict"]["passed"])
            )
            plans.event(
                session,
                p,
                "task.waiting" if waiting else "task_run.succeeded",
                {
                    "task_id": encode_id("tk", t.id),
                    "task_run_id": encode_id("tr", r.id),
                    "attempt": r.attempt,
                    "output_ports": outputs,
                },
            )
            if not internal and suggestions:
                from ..tasks.supplemental import apply

                apply(session, p, t, suggestions)
            if waiting:
                t.status, r.status, t.ended_at, r.ended_at = "WAITING", "waiting", None, None
                t.waiting_reason = "approval" if t.kind == "approval" else "needs_attention"
            if (
                p.source == "workflow"
                and t.task_key == "review"
                and outputs["verdict"]["status"] == "request_revision"
            ):
                p.status, p.waiting_reason = "waiting", "needs_attention"
                plans.event(
                    session,
                    p,
                    "plan.waiting",
                    {"waiting_reason": "needs_attention", "review_verdict": outputs["verdict"]},
                )
            else:
                settle(session, p, plans.task_rows(session, p))
            session.commit()
    except TurnCancelled:
        pass
    except Exception as error:
        if not isinstance(error, DomainError):
            log.exception("Task dispatch failed")
        with session_factory()() as s:
            p, t, r = context(s, ids)
            if active(p, t, r):
                fail(s, p, t, r, dispatch_error(p, t, error))
                settle(s, p, plans.task_rows(s, p))
                s.commit()
    finally:
        done.set()


def schedule_tick(pool):
    from ...delivery.release_control import permit_work

    managed = exists().where(PlanEvent.plan_id == Plan.id, PlanEvent.type == "plan.created")
    runnable = ("planned", "running")
    with session_factory()() as session:
        plan_ids = list(session.scalars(
            select(Plan.id)
            .where(managed, Plan.status.in_(runnable), Plan.runtime_version == 1)
            .order_by((Plan.status == "planned"), Plan.created_at, Plan.id)
        ))
    for plan_id in plan_ids:
        try:
            with session_factory()() as session:
                if not permit_work(session, plan_id=plan_id):
                    continue
                session.execute(text("SELECT pg_advisory_xact_lock(782512004)"))
                plan = plans.locked(session, plan_id)
                if plan is None or plan.status not in runnable:
                    continue
                if plan.status == "planned":
                    if running_plan_count(session) >= 3:
                        continue
                    plan.status, plan.started_at = "running", now()
                    plans.event(session, plan, "plan.started")
                jobs = claim(session, plan, agent_counts(session))
                session.commit()
            for ids in jobs:
                pool.submit(dispatch, ids)
        except Exception:
            log.exception("Plan scheduler failed for %s", plan_id)


def serve(stopping):
    with ThreadPoolExecutor(max_workers=12, thread_name_prefix="task") as pool:
        while not stopping.wait(0.5):
            try:
                schedule_tick(pool)
            except Exception:
                log.exception("Plan scheduler tick failed")
