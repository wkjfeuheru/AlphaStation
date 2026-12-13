"""User controls for an admitted research, with version-bound decisions."""
from finance_multiagent.application.compat.profiles import profile_for_plan
from dataclasses import replace
from uuid import UUID

from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
from finance_multiagent.infrastructure.persistence.models.planning import Supplement
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import admission as admission
from finance_multiagent.application.research import routing as request_router
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.tasks import TERMINAL
from finance_multiagent.shared.errors import require


def supplement_view(row):
    return {"id": str(row.id), "content": row.content, "file_refs": row.file_refs, "status": row.status,
            "applied_plan_version": row.applied_plan_version, "created_at": row.created_at.isoformat()}


def version(plan, expected):
    require(expected is not None and expected.strip().strip('"') == str(plan.plan_version), "stale_version", "计划版本已变更",
            {"current_version": plan.plan_version})


def authorized(session, plan, user):
    require(plan.orchestration is not None and plan.execution_status not in TERMINAL | {"CANCELLING"},
            "state_conflict", "研究当前不可继续调整")
    require((plan.root_spec or {}).get("initiator_id") == str(user.id),
            "permission_denied", "请由研究发起人处理")
    require(root.authorized(session, plan), 'permission_denied', '当前研究权限不可用')


def complete_initial_budget(session, plan, user, expected):
    """Apply currently configured caps to missing dimensions of a never-started research."""
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetEntry
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    from finance_multiagent.application.research import budget as budget

    plan = root.locked(session, plan.id)
    version(plan, expected)
    require((plan.root_spec or {}).get("initiator_id") == str(user.id) and root.authorized(session, plan),
            "permission_denied", "请由当前有权的研究发起人处理预算")
    reason = session.scalar(select(PlanEvent.payload["reason"].astext).where(
        PlanEvent.plan_id == plan.id, PlanEvent.type == "plan.waiting").order_by(PlanEvent.seq.desc()).limit(1))
    require(plan.execution_status == "WAITING" and reason == "budget_unconfigured"
            and not plan.pause_requested and not plan.current_plan_run_id, "state_conflict", "研究未在等待初始预算")
    accounts = list(session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == plan.id)))
    require(not any(a.spent or a.held for a in accounts)
            and not session.scalar(select(BudgetEntry.identity).where(BudgetEntry.plan_id == plan.id).limit(1))
            and not session.scalar(select(PlanRun.id).where(PlanRun.plan_id == plan.id).limit(1)),
            "state_conflict", "已有执行或消费记录，不能重设初始预算")
    profile = plan.orchestration.get("budget_policy", {}).get("research_type", "default")
    policy = budget.configured_policy(session.get(Workspace, plan.workspace_id), profile)
    missing = budget.DIMENSIONS - {a.dimension for a in accounts if a.limit_amount is not None}
    require(all(policy[d].get("limit") is not None for d in missing),
            "budget_unconfigured", "服务端尚未配置完整初始预算")
    plan.plan_version += 1
    root.resume(session, plan.id)
    budget.configure(session, plan.id, {d:policy[d] for d in missing})
    from finance_multiagent.shared.serialization import digest
    policy_snapshot = budget.snapshot(session,plan)["accounts"]
    configured = {k:{"limit":v["limit"],"reserve":v["reserve"]} for k,v in policy_snapshot.items()}
    plan.orchestration = {**plan.orchestration,"budget_policy":{"research_type":profile,"initial":configured,"version":digest(configured)}}


def submit_supplement(session, plan, user, body):
    authorized(session, plan, user)
    content = body.get("content")
    require(isinstance(content, str) and 0 < len(content.strip()) <= 20000,
            "invalid_argument", "请提供 1–20000 字补充要求")
    turn_id = None
    if body.get("source_turn_id"):
        turn_id = parse_id("tu", body["source_turn_id"])
        turn = session.get(Turn, turn_id)
        require(turn and turn.thread_id == plan.origin_thread_id and turn.workspace_id == plan.workspace_id,
                "not_found", "来源消息不存在")
    files = admission.file_metadata(session, plan.workspace_id, body.get("file_refs", []))
    row = Supplement(id=new_uuid(), plan_id=plan.id, user_id=user.id, source_turn_id=turn_id, content=content,
                     file_refs=files, status="received", created_at=now())
    session.add(row)
    session.flush()
    root.emit(session, plan.id, "supplement.received", {"supplement_id": str(row.id)})
    from finance_multiagent.application.research.contracts.state import WAIT_REASONS
    if plan.execution_status == "WAITING" and not plan.pause_requested and (plan.orchestration.get("wait") or {}).get("reason") in WAIT_REASONS:
        root.resume(session, plan.id)
    return supplement_view(row)


def confirm_route(session, plan, user, body):
    authorized(session, plan, user)
    require(plan.execution_status == "WAITING" and not plan.pause_requested,
            "state_conflict", "路由确认当前不可应用")
    current = session.get(RouteDecision, plan.route_decision_id)
    require(current and str(current.id) == body.get("decision_id") and current.decision["status"] == "confirm",
            "stale_version", "路由决策已变更")
    mode = current.decision["candidate"]
    require(body.get("mode") == mode, "contract_violation", "确认模式与建议不一致")
    modes, available = admission.capabilities(session, plan)
    data = current.decision
    require(mode in modes and (not plan.orchestration["constraints"].get("no_code") or mode not in request_router.CODE_MODES)
            and set(data["features"].get("requirements", [])) <= available,
            "capability_unavailable", "建议模式所需能力当前不可用")
    if mode == "direct":
        from finance_multiagent.application.research.orchestration import ready_to_finish
        require(ready_to_finish(session, plan), "state_conflict", "仍有必要步骤未完成")
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
    decision = replace(request_router.Decision(**data), status="selected", selected_mode=mode,
                       reason="研究发起人确认切换模式")
    plan.plan_version += 1
    if run and run.status == "waiting":
        run.expected_plan_version = plan.plan_version
    plan.orchestration = {**plan.orchestration, "requested_mode": mode,
                          "phase": plan.orchestration["phase"] + 1, "wait": None}
    admission.record_decision(session, plan, decision, run_id=run.id if run else None)
    apply_route_clarifications(session, plan, decision)
    root.resume(session, plan.id)


def route_clarifications(session, plan, refs):
    if not refs:
        return []
    return list(session.scalars(select(Supplement).where(
        Supplement.plan_id == plan.id, Supplement.id.in_([UUID(ref) for ref in refs]),
        Supplement.status == "received").order_by(Supplement.created_at, Supplement.id)))


def apply_route_clarifications(session, plan, decision):
    rows = route_clarifications(session, plan, decision.clarification_ids)
    for row in rows:
        row.status, row.applied_plan_version = "applied", plan.plan_version
        root.emit(session, plan.id, "supplement.applied",
                  {"supplement_id": str(row.id), "plan_version": plan.plan_version})
    plan.orchestration = {**plan.orchestration, "clarification_ids": [],
                          "context": [*plan.orchestration["context"], *[row.content for row in rows]]}


def advance_input(session, plan):
    """Clarification stays on the same research and retains the original objective."""
    state = plan.orchestration
    waiting_for_input = state.get('routing') == 'clarify' or (
        profile_for_plan(plan).planning == "off" and state.get('routing') == 'selected' and
        (state.get('wait') or {}).get('reason') == 'new_requirements')
    if plan.execution_status != "WAITING" or plan.pause_requested or not waiting_for_input:
        return False
    rows = list(session.scalars(select(Supplement).where(Supplement.plan_id == plan.id,
                            Supplement.status == "received").order_by(Supplement.created_at, Supplement.id)))
    staged = set(state.get("clarification_ids", []))
    new_rows = [row for row in rows if str(row.id) not in staged]
    if not new_rows:
        return False
    plan.orchestration = {**state, "routing": "pending", "clarification_seen": str(new_rows[-1].id),
                          "clarification_ids": [str(row.id) for row in rows]}
    plan.inputs = {**plan.inputs, "attachments": [*plan.inputs["attachments"], *[f for r in new_rows for f in r.file_refs]]}
    plan.plan_version += 1
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
    if run and run.status == 'waiting':
        run.expected_plan_version = plan.plan_version
    session.flush()
    root.resume(session, plan.id)
    return True

