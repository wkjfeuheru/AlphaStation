"""Application commands and queries; caller supplies request metadata and transaction."""
from finance_multiagent.application.requests import RequestMetadata
from finance_multiagent.application.accounts.access import workspace_scope
from datetime import timedelta
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session
from finance_multiagent.infrastructure.persistence.pagination import paginate
from finance_multiagent.application.accounts.access import owned_plan as owned
from finance_multiagent.shared.serialization import iso
from finance_multiagent.shared.serialization import money
from finance_multiagent.application.provenance.queries import listing as sources
from finance_multiagent.infrastructure.persistence.models.models import ApiIdempotency
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import plans
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


def agent_roles(s: Session = None):
    from finance_multiagent.application.research.roles import catalog

    current_user(s)
    return {"items": [
        {"id": role.id, "name": role.name, "description": role.description,
         "version": role.version, "enabled": role.enabled}
        for role in catalog().values()
    ]}


def plan_instances(plan_id: str, s: Session = None):
    from finance_multiagent.application.research.delegation import instances

    return {"items": instances(s, owned(s, plan_id).id)}


def instance_detail(instance_id: str, s: Session = None):
    from finance_multiagent.infrastructure.persistence.models.subagents import SubagentDispatch
    from finance_multiagent.infrastructure.persistence.models.subagents import SubagentInstance
    from finance_multiagent.application.research.delegation import detail

    ident = parse_id("ins", instance_id)
    instance = s.get(SubagentInstance, ident)
    row = s.get(SubagentDispatch, instance.dispatch_id if instance else ident)
    require(row, "not_found", "子 Agent 实例不存在")
    owned(s, encode_id("pl", row.plan_id))
    return detail(s, row, instance)


def task_view(s, t, history=False):
    from finance_multiagent.application.provenance.evidence import run_content
    from finance_multiagent.application.provenance.evidence import redact_result
    view = {
        "id": encode_id("tk", t.id),
        "plan_id": encode_id("pl", t.plan_id),
        "task_key": t.task_key,
        "task_version": getattr(t, 'task_version', 1),
        "logical_step_id": str(t.logical_step_id) if getattr(t, 'logical_step_id', None) else None,
        "replaces_task_id": encode_id('tk', t.replaces_task_id) if getattr(t, 'replaces_task_id', None) else None,
        "kind": t.kind,
        "profile": t.profile,
        "status": t.status,
        "waiting_reason": t.waiting_reason,
        "attempts": t.attempts,
        "max_attempts": t.max_attempts,
        "revision_count": t.revision_count,
        "last_error": t.last_error,
        "current_task_run_id": encode_id("tr", t.current_task_run_id) if t.current_task_run_id else None,
        "skill_binding": t.skill_binding,
        "input_ports": list(t.input_bindings),
        "output_ports": list(t.outputs_spec),
        "brief": redact_result(s, {key: value for key, value in t.brief.items() if key != "program"}, workspace=t.workspace_id),
        "input_bindings": t.input_bindings,
        "outputs_spec": t.outputs_spec,
    }
    if history:
        from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
        from finance_multiagent.infrastructure.persistence.program_queue import public

        view["sandbox_executions"] = [public(item) for item in s.scalars(select(SandboxExecution)
            .where(SandboxExecution.task_id == t.id).order_by(SandboxExecution.queued_at.desc()).limit(32))]
        view["task_runs"] = [
            {
                "id": encode_id("tr", r.id),
                "task_id": view["id"],
                "attempt": r.attempt,
                "status": r.status,
                "resolved_inputs": run_content(s, r, r.resolved_inputs),
                "input_fingerprint": r.input_fingerprint,
                "skill_binding": r.skill_binding,
                "output_ports": run_content(s, r, r.output_ports),
                "usage": r.usage_json,
                "tool_surface_hash": r.tool_surface_hash,
                "error": r.error,
                "superseded_by": encode_id("tr", r.superseded_by) if r.superseded_by else None,
                "started_at": iso(r.started_at),
                "ended_at": iso(r.ended_at),
            }
            for r in s.scalars(select(TaskRun).where(TaskRun.task_id == t.id).order_by(TaskRun.attempt.desc()))
        ]
    return view


def plan_view(s, p, detail=False, batch=None):
    root = getattr(p, 'runtime_version', 1) == 2
    if root and detail:
        p = plans.locked(s, p.id)
    summary = dict.fromkeys(("pending", "ready", "running", "retrying", "recovering", "cancelling",
                             "succeeded", "failed", "waiting", "cancelled"), 0)
    if batch is None:
        rows = plans.task_rows(s, p)
        if p.orchestration is not None:
            superseded = {task.replaces_task_id for task in rows if task.replaces_task_id}
            rows = [task for task in rows if task.id not in superseded]
        for task in rows:
            summary[task.status.lower()] += 1
        cost, tokens = s.execute(select(func.sum(CostLedger.cost_cny),
            func.sum(CostLedger.prompt_tokens + CostLedger.completion_tokens)).where(CostLedger.plan_id == p.id)).one()
    else:
        summary.update(batch["tasks"].get(p.id, {}))
        cost, tokens = batch["costs"].get(p.id, (0, 0))
    view = {
        "id": encode_id("pl", p.id),
        "workspace_id": encode_id("ws", p.workspace_id),
        "source": p.source,
        "origin_thread_id": encode_id("th", p.origin_thread_id) if p.origin_thread_id else None,
        "mode_rationale": p.mode_rationale,
        "status": p.status,
        "waiting_reason": p.waiting_reason,
        "title": p.title,
        "pause_requested": p.pause_requested,
        "ticker": p.inputs.get("ticker"),
        "posture": p.posture,
        "posture_reason": p.posture_reason,
        "inputs": p.inputs,
        "plan_version": p.plan_version,
        "completion_policy": p.completion_policy,
        "completion_verdict": p.completion_verdict,
        "task_summary": {"total": sum(summary.values()), **summary},
        "cost_cny": money(cost or 0),
        "tokens": tokens or 0,
        "created_by": p.created_by,
        "started_at": iso(p.started_at),
        "ended_at": iso(p.ended_at),
        "created_at": iso(p.created_at),
        "updated_at": iso(p.updated_at),
    }
    if detail:
        from finance_multiagent.application.research.contracts.state import view as contract_view
        view["research_contract"] = contract_view(p)
        from finance_multiagent.application.operations.approval_views import brief
        from finance_multiagent.infrastructure.persistence.models.approvals import Approval

        approvals = [
            brief(approval, hash_value)
            for approval, hash_value in s.execute(
                select(Approval, Artifact.sha256).join(Artifact, Artifact.id == Approval.artifact_id)
                .where(Approval.plan_id == p.id, Approval.superseded_by.is_(None))
                .order_by(Approval.created_at.desc(), Approval.id.desc())
            )
        ]
        view.update(
            tasks=[task_view(s, t) for t in rows],
            dependencies=[
                {"from_task_id": encode_id("tk", e.from_task_id), "to_task_id": encode_id("tk", e.to_task_id)}
                for e in plans.edges(s, p)
            ],
            evaluator_task_id=encode_id("tk", p.evaluator_task_id) if p.evaluator_task_id else None,
            template=p.template_name,
            template_snapshot_hash=p.template_snapshot_hash,
            activated_optional_task_keys=p.activated_optional_task_keys,
            approvals=approvals,
            pending_approvals=[a for a in approvals if a["status"] == "pending" and not a["overdue"]],
        )
    if root:
        from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
        from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
        from finance_multiagent.infrastructure.events.cursors import encode
        from finance_multiagent.application.delivery.results.service import public_run_ports
        from finance_multiagent.application.delivery.results.service import status_view
        from finance_multiagent.application.compat.profiles import profile_for_plan
        active_profile = profile_for_plan(p)
        view["harness_profile"] = active_profile.to_dict()
        view["tool_execution"] = ["direct", "ptc"] if active_profile.ptc else ["direct"]
        view.update(execution_status=p.execution_status, execution_mode=p.execution_mode or ('direct' if p.source == 'direct' else None),
            current_plan_run_id=encode_id('prun', p.current_plan_run_id) if p.current_plan_run_id else None,
            snapshot_seq=p.event_seq,
            event_cursor=encode('plan', p.id, p.workspace_id, (batch['actor'] if batch else current_user(s).id), p.event_seq),
            active_ms=p.active_ms)
        view.update(batch["deliveries"].get(p.id, {}) if batch else status_view(s, p))
        if p.orchestration is not None:
            from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
            decision = (batch["routes"].get(p.route_decision_id) if batch else s.get(RouteDecision, p.route_decision_id)) if p.route_decision_id else None
            view.update(routing_status=p.orchestration.get('routing'),
                        route_decision_id=str(decision.id) if decision else None,
                        route_candidate=decision.decision['candidate'] if decision else None)
        if p.execution_status == 'WAITING':
            waiting = batch['waits'].get(p.id) if batch else s.scalar(select(PlanEvent).where(PlanEvent.plan_id == p.id, PlanEvent.type == 'plan.waiting')
                               .order_by(PlanEvent.seq.desc()).limit(1))
            view["can_complete_initial_budget"] = bool(detail and waiting and waiting.payload.get("reason") == "budget_unconfigured"
                and not p.current_plan_run_id and not p.pause_requested and (p.root_spec or {}).get("initiator_id") == str(current_user(s).id))
            view['waiting_condition'] = {'reason': waiting.payload.get('reason'), 'event_id': str(waiting.id)} if waiting else None
        if detail:
            view['plan_runs'] = [{'id': encode_id('prun', r.id), 'attempt': r.attempt, 'status': r.status,
                'checkpoint_id': r.checkpoint_id, 'output_ports': public_run_ports(s, p, r.output_ports, run=r), 'error': r.error,
                'started_at': iso(r.started_at), 'ended_at': iso(r.ended_at)}
                for r in s.scalars(select(PlanRun).where(PlanRun.plan_id == p.id).order_by(PlanRun.attempt))]
            view['budget'] = {a.dimension: {'limit': str(a.limit_amount) if a.limit_amount is not None else None,
                'spent': str(a.spent), 'held': str(a.held), 'closure_reserve': str(a.closure_reserve)}
                for a in s.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == p.id))}
    return view


def list_views(s, rows):
    from uuid import UUID
    from sqlalchemy.orm import aliased
    from finance_multiagent.infrastructure.persistence.models.delivery import DeliveryRecord
    from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision

    ids = [row.id for row in rows]
    if not ids:
        return []
    replacement = aliased(Task)
    dynamic = [row.id for row in rows if row.orchestration is not None]
    counts = select(Task.plan_id, Task.status, func.count()).where(Task.plan_id.in_(ids))
    if dynamic:
        replaced = select(replacement.id).where(replacement.plan_id == Task.plan_id,
                                                  replacement.replaces_task_id == Task.id).exists()
        counts = counts.where(~Task.plan_id.in_(dynamic) | ~replaced)
    tasks = {}
    for ident, status, count in s.execute(counts.group_by(Task.plan_id, Task.status)):
        tasks.setdefault(ident, {})[status.lower()] = count
    costs = {ident: (cost, tokens) for ident, cost, tokens in s.execute(select(CostLedger.plan_id,
        func.sum(CostLedger.cost_cny), func.sum(CostLedger.prompt_tokens + CostLedger.completion_tokens))
        .where(CostLedger.plan_id.in_(ids)).group_by(CostLedger.plan_id))}
    routes = {r.id: r for r in s.scalars(select(RouteDecision).where(RouteDecision.id.in_(
        [row.route_decision_id for row in rows if row.route_decision_id])))}
    waits = {e.plan_id: e for e in s.scalars(select(PlanEvent).where(PlanEvent.type == 'plan.waiting',
        PlanEvent.plan_id.in_([row.id for row in rows if row.execution_status == 'WAITING']))
        .distinct(PlanEvent.plan_id).order_by(PlanEvent.plan_id, PlanEvent.seq.desc()))}
    configs = {row.id: row.orchestration["delivery"] for row in rows if (row.orchestration or {}).get("delivery")}
    records = {}
    for record in s.scalars(select(DeliveryRecord).where(DeliveryRecord.result_version_id.in_(
            [UUID(c["candidate"]) for c in configs.values() if c.get("candidate")])).order_by(DeliveryRecord.purpose)):
        records.setdefault(record.result_version_id, {})[record.purpose] = record.status
    deliveries = {}
    for ident, config in configs.items():
        candidate = UUID(config["candidate"]) if config.get("candidate") else None
        statuses = records.get(candidate, {})
        deliveries[ident] = {"result_version_id": encode_id("rv", candidate) if candidate else None,
            "delivery_status": statuses.get(config["purpose"], next(iter(statuses.values()), "incomplete"))}
    batch = dict(tasks=tasks, costs=costs, waits=waits, routes=routes, deliveries=deliveries, actor=current_user(s).id)
    return [plan_view(s, row, batch=batch) for row in rows]


def create(
    request: RequestMetadata, body: dict, key: str | None = None, s: Session = None
):
    actor = encode_id("us", current_user(s).id)
    if key:
        s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": actor + "/plans/" + key}
        )
        old = s.scalar(
            select(ApiIdempotency).where(
                ApiIdempotency.path == "/plans", ApiIdempotency.actor_id == actor, ApiIdempotency.key == key
            )
        )
        if old:
            require(
                old.request_hash == digest(body).removeprefix("sha256:"),
                "idempotency_conflict",
                "幂等键对应不同请求",
            )
            owned(s, old.response_json['id'])
            return old.response_json
    if 'objective' in body:
        from finance_multiagent.application.research.admission import admit
        p = admit(s, body)
    else:
        require(body.get('source') == 'direct', 'execution_mode_invalid', '新研究请提交 objective 与可选 requested_mode')
        p = plans.create(s, body)
    result = plan_view(s, p)
    if key:
        s.add(
            ApiIdempotency(
                id=new_uuid(),
                actor_id=actor,
                path="/plans",
                key=key,
                request_hash=digest(body).removeprefix("sha256:"),
                response_status=201,
                response_json=result,
                expires_at=now() + timedelta(hours=24),
            )
        )
    audit(s, p, "create", request)
    s.commit()
    return result


def audit(s, p, action, request, detail=None):
    record(
        s,
        workspace_id=p.workspace_id,
        actor=current_user(s),
        action="plan." + action,
        target_type="plan",
        target_id=p.id,
        detail=detail or {},
        request_id=request.request_id,
    )


def listing(
    workspace_id: str | None = None,
    status: str | None = None,
    source: str | None = None,
    execution_mode: str | None = None,
    ticker: str | None = None,
    q: str | None = None,
    waiting_reason: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = None,
):
    user = current_user(s)
    query = select(Plan).join(Workspace, Workspace.id == Plan.workspace_id).where(workspace_scope(user))
    if workspace_id:
        query = query.where(Plan.workspace_id == owned_workspace(s, user, workspace_id).id)
    if status:
        query = query.where(Plan.status.in_(status.split(",")))
    if source:
        query = query.where(Plan.source == source)
    if execution_mode:
        query = query.where(Plan.execution_mode == execution_mode)
    if ticker:
        query = query.where(Plan.inputs["ticker"].astext == ticker)
    if waiting_reason:
        query = query.where(Plan.waiting_reason == waiting_reason)
    if q:
        conditions = [Plan.title.ilike("%" + q + "%"), Plan.inputs["ticker"].astext.ilike("%" + q + "%")]
        if q.startswith("pl_"):
            try:
                conditions.append(Plan.id == parse_id("pl", q))
            except DomainError:
                pass
        query = query.where(or_(*conditions))
    return paginate(s, query, Plan.id, cursor, limit, descending=True, batch_view=list_views)


def detail(plan_id: str, s: Session = None):
    return plan_view(s, owned(s, plan_id), True)


def plan_tasks(plan_id: str, s: Session = None):
    snapshot = plan_view(s, owned(s, plan_id), True)
    return {k: snapshot[k] for k in ('tasks', 'dependencies', 'plan_version')}


def list_supplements(plan_id: str, s: Session = None):
    from finance_multiagent.infrastructure.persistence.models.planning import PlanChange
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement
    from finance_multiagent.application.research.controls import supplement_view
    p = owned(s, plan_id)
    rows=list(s.scalars(select(Supplement).where(Supplement.plan_id==p.id).order_by(Supplement.created_at.desc()).limit(100)))
    versions={row.applied_plan_version for row in rows if row.applied_plan_version is not None}
    changes={row.new_version:row.outcome for row in s.scalars(select(PlanChange).where(
        PlanChange.plan_id==p.id,PlanChange.new_version.in_(versions)))} if versions else {}
    stage=((p.orchestration or {}).get("pending_edit") or {}).get("payload",{})
    pending=set(stage.get("apply_supplements",[]))
    contract = (p.orchestration or {}).get("research_contract") or {}
    return {"items":[{**supplement_view(row),"application_status":
        "pending" if str(row.id) in pending and row.status=="received" else row.status,
        "constraint_revision":contract.get("source_revisions",{}).get("supplement:" + str(row.id)),
        "constraint_status":("applied" if "supplement:" + str(row.id) in contract.get("processed_sources",[])
                             else contract.get("status", "pending") if row.status == "received" else "legacy"),
        "affected_steps":changes.get(row.applied_plan_version,{}).get("affected",[])} for row in rows]}


def mutation_receipt(s, path, key, body, version):
    from finance_multiagent.infrastructure.persistence.idempotency import find_receipt
    require(key and len(key) <= 160, 'invalid_argument', '请提供 Idempotency-Key')
    actor = encode_id('us', current_user(s).id)
    signature = digest({'body': body, 'version': version}).removeprefix('sha256:')
    return actor, signature, find_receipt(s, actor, path, key, signature, durable=True)


def supplement(plan_id: str, body: dict, request: RequestMetadata, s: Session = None,
               key: str | None = None):
    from finance_multiagent.application.research import controls as control
    from finance_multiagent.infrastructure.persistence import idempotency
    path = request.path
    actor, signature, receipt = mutation_receipt(s, path, key, body, None)
    p = owned(s, plan_id, True)
    if receipt:
        return receipt.response_json
    result = control.submit_supplement(s, p, current_user(s), body)
    idempotency.save_receipt(s, actor, path, key, signature, 202, result, durable=True)
    audit(s, p, 'supplement', request, {'supplement_id': result['id']})
    s.commit()
    return result


def route_confirmation(plan_id: str, body: dict, request: RequestMetadata, s: Session = None,
                       key: str | None = None,
                       expected: str | None = None):
    from finance_multiagent.application.research import controls as control
    from finance_multiagent.infrastructure.persistence import idempotency
    path = request.path
    actor, signature, receipt = mutation_receipt(s, path, key, body, expected)
    p = owned(s, plan_id, True)
    if receipt:
        return receipt.response_json
    control.version(p, expected)
    control.confirm_route(s, p, current_user(s), body)
    audit(s, p, 'route_confirmation', request, {'decision_id': body['decision_id']})
    result = plan_view(s, p)
    idempotency.save_receipt(s, actor, path, key, signature, 202, result, durable=True)
    s.commit()
    return result


def cancel_task(task_id: str, body: dict, request: RequestMetadata, s: Session = None,
                key: str | None = None,
                expected: str | None = None):
    from finance_multiagent.infrastructure.persistence import idempotency
    from finance_multiagent.application.research import planning as dynamic_plan
    from finance_multiagent.application.research import controls as control
    path = request.path
    actor, signature, receipt = mutation_receipt(s, path, key, body, expected)
    ident = parse_id('tk', task_id)
    row = s.get(Task, ident)
    require(row, 'not_found', '任务不存在')
    p = owned(s, encode_id('pl', row.plan_id), True)
    if receipt:
        return receipt.response_json
    control.authorized(s, p, current_user(s))
    control.version(p, expected)
    reason = body.get('reason') or '用户取消分支'
    require(isinstance(reason, str) and len(reason) <= 2000, 'invalid_argument', '取消原因无效')
    row = dynamic_plan.cancel_branch(s, p.id, ident, reason=reason)
    audit(s, p, 'cancel_task', request, {'task_id': task_id})
    result = task_view(s, row)
    idempotency.save_receipt(s, actor, path, key, signature, 202, result, durable=True)
    s.commit()
    return result


def task(task_id: str, s: Session = None):
    t = s.get(Task, parse_id("tk", task_id))
    require(t, "not_found", "任务不存在")
    owned(s, encode_id("pl", t.plan_id))
    return task_view(s, t, True)


def ptc_reconciliation(plan_id, s):
    from finance_multiagent.application.research.program_recovery import evidence
    plan = owned(s, plan_id)
    items = evidence(s, plan, current_user(s))
    return {"version": plan.plan_version, "items": [proof for _, proof in items.values()]}


def reconcile_ptc(plan_id, request, body, key, expected, s):
    from finance_multiagent.application.research.program_recovery import settle
    from finance_multiagent.infrastructure.persistence import idempotency

    actor, signature, receipt = mutation_receipt(s, request.path, key, body, expected)
    plan = owned(s, plan_id, True)
    if receipt:
        return receipt.response_json
    result = settle(s, plan, current_user(s), body["invocation_ids"], expected)
    audit(s, plan, "ptc_reconciled", request, result)
    idempotency.save_receipt(s, actor, request.path, key, signature, 200, result, durable=True)
    s.commit()
    return result


def timeline(plan_id: str, s: Session=None):
    plan=owned(s,plan_id)
    events=list(s.scalars(select(PlanEvent).where(PlanEvent.plan_id==plan.id)
                          .order_by(PlanEvent.seq.desc()).limit(100)))
    permitted={"task_id","task_key","tool","status","reason","language","error_code","plan_seq","ts"}
    return {"items":[{"type":event.type,"seq":event.seq,
        **{key:value for key,value in event.payload.items() if key in permitted}}
        for event in reversed(events)]}


def pause(plan_id: str, request: RequestMetadata, s: Session = None):
    p = owned(s, plan_id, True)
    require(
        p.status in {"planned", "running"} or p.waiting_reason == "paused",
        "plan_state_invalid",
        "计划当前不可暂停",
    )
    p.pause_requested = True
    if p.runtime_version == 2:
        from finance_multiagent.application.research.root_state import transition
        if p.execution_status == 'PENDING':
            transition(s, p, 'WAITING', reason='paused')
        plans.event(s, p, 'plan.pause_requested')
        audit(s, p, 'pause', request)
        s.commit()
        return plan_view(s, p)
    if not any(t.status == "RUNNING" for t in plans.task_rows(s, p)):
        p.status, p.waiting_reason = "waiting", "paused"
    plans.event(s, p, "plan.pause_requested")
    audit(s, p, "pause", request)
    s.commit()
    return plan_view(s, p)


def complete_initial_budget(plan_id: str, request: RequestMetadata, s: Session = None,
                            expected: str | None = None):
    from finance_multiagent.application.research import controls as research_controls
    p = owned(s, plan_id, True)
    research_controls.complete_initial_budget(s, p, current_user(s), expected)
    audit(s, p, "initial_budget.completed", request)
    s.commit()
    return plan_view(s, p)


def resume(plan_id: str, request: RequestMetadata, s: Session = None):
    p = owned(s, plan_id, True)
    if p.runtime_version == 2:
        require(p.execution_status == 'WAITING' and p.pause_requested,
                'plan_not_paused', '研究没有可恢复的用户暂停')
        from finance_multiagent.application.research.root_state import resume as resume_root
        p.pause_requested = False
        resume_root(s, p.id)
        audit(s, p, 'resume', request)
        s.commit()
        return plan_view(s, p)
    from finance_multiagent.application.operations.release import require_resumption

    require_resumption(s, p.id)
    require(p.pause_requested and p.status in {"waiting", "running"}, "plan_not_paused", "计划没有暂停")
    p.pause_requested, p.status, p.waiting_reason = False, "planned", None
    plans.event(s, p, "plan.resumed")
    audit(s, p, "resume", request)
    s.commit()
    return plan_view(s, p)


def cancel(plan_id: str, request: RequestMetadata, body: dict | None = None, s: Session = None):
    p = owned(s, plan_id, True)
    reason = (body or {}).get("reason")
    plans.cancel(s, p, reason)
    audit(s, p, "cancel", request, {"reason": reason})
    s.commit()
    return plan_view(s, p)


def append(plan_id: str, request: RequestMetadata, body: dict, s: Session = None):
    p = owned(s, plan_id, True)
    plans.append_research(s, p, body)
    audit(s, p, "append", request)
    s.commit()
    return plan_view(s, p, True)


def member(s, p, task_id):
    t = s.get(Task, parse_id("tk", task_id))
    require(t and t.plan_id == p.id, "not_found", "任务不属于该计划")
    return t


def retry(plan_id: str, task_id: str, request: RequestMetadata, s: Session = None):
    p = owned(s, plan_id, True)
    require(p.orchestration is None, 'state_conflict', '请通过补充要求由主 Agent 组织补救')
    t = member(s, p, task_id)
    require(p.status != "cancelled" and t.status == "FAILED", "task_not_failed", "仅失败任务可重试")
    require(t.attempts < t.max_attempts, "attempt_limit_reached", "已达尝试上限")
    t.status, t.last_error, t.ended_at = "READY", None, None
    p.status, p.waiting_reason, p.ended_at = "planned", None, None
    plans.event(s, p, "task.retry_requested", {"task_id": task_id})
    audit(s, p, "retry", request)
    s.commit()
    return task_view(s, t, True)


def revise(plan_id: str, task_id: str, request: RequestMetadata, body: dict, s: Session = None):
    p = owned(s, plan_id, True)
    result = plans.revise(s, p, member(s, p, task_id), body)
    audit(s, p, "revise", request, result)
    s.commit()
    return result


def degrade(plan_id: str, task_id: str, request: RequestMetadata, body: dict | None=None, s: Session=None):
    from finance_multiagent.application.accounts.auth import account_mode
    from finance_multiagent.application.accounts.access import network_admin
    require(account_mode() and network_admin(current_user(s)), "forbidden", "仅已认证管理员可降级")
    plan = owned(s,plan_id,True)
    task = member(s,plan,task_id)
    reason=(body or {}).get("reason")
    require(isinstance(reason,str) and reason.strip(),"invalid_argument","需要降级理由")
    run=s.get(TaskRun,task.current_task_run_id) if task.current_task_run_id else None
    require(plan.status=="waiting" and plan.template_name=="report_comment" and "review" in plan.activated_optional_task_keys
            and task.task_key=="review" and task.status=="WAITING" and task.last_error=="review_runtime_failed"
            and task.attempts>=task.max_attempts and run and run.status=="failed" and not run.output_ports,
            "optional_task_degrade_denied","仅技术失败且耗尽重试的可选审核可降级")
    task.status,task.last_error,task.waiting_reason="CANCELLED","optional_task_degrade",None
    plan.status,plan.waiting_reason="running",None
    fields={"task_id":task_id,"reason":reason.strip()}
    record(s,workspace_id=plan.workspace_id,actor=current_user(s),action="optional_task_degrade",
           target_type="task",target_id=task.id,detail=fields,request_id=request.request_id)
    plans.event(s,plan,"task.cancelled",fields)
    s.commit()
    return plan_view(s,plan,True)


def plan_sources(
    plan_id: str,
    task_run_id: str | None = None,
    source: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = None,
):
    owned(s, plan_id)
    return sources(
        session=s, plan_id=plan_id, task_run_id=task_run_id, source=source, cursor=cursor, limit=limit
    )

