"""Admission of a single research root from either user entry point."""
from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import routing as request_router
from finance_multiagent.application.compat.profiles import from_legacy
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.application.research import execution as task_runtime
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.shared.clock import now
from finance_multiagent.application.research.direct_plan import build_direct_plan
from finance_multiagent.infrastructure.persistence.execution_budget import configure
from finance_multiagent.application.research.budget import configured_policy
from finance_multiagent.application.operations.release import require_admission
from finance_multiagent.shared.errors import require
from finance_multiagent.application.research.workflows import DATA


def capabilities(session, plan):
    from finance_multiagent.application.research.root_worker import spec
    agent = spec(plan)
    agent.skill_binding = None  # Discover authorized capabilities before evaluating a skill's requirements.
    available = {cap for tool, _ in task_runtime.surface(session, agent) for cap in tool.capabilities}
    from finance_multiagent.application.runtime import sandbox
    images = sandbox().images
    modes = {"direct", "planning"}
    if images() and not (plan.orchestration or {}).get("constraints", {}).get("no_code"):
        modes.update({"ptc", "hybrid"})
    return modes, available


def route_input(session, plan, classify, *, requested_mode=None):
    state = plan.orchestration
    modes, available = capabilities(session, plan)
    return request_router.route(
        plan.inputs["question"], classify=classify, capabilities=modes,
        requested_mode=requested_mode, constraints=state["constraints"], tool_execution=state.get("tool_execution"),
        context=state["context"], attachments=plan.inputs["attachments"],
        available_requirements=available,
    )


def record_decision(session, plan, decision, *, run_id=None, purpose_input=None):
    if purpose_input is not None:
        from finance_multiagent.application.delivery.results.service import update_intent
        update_intent(plan, purpose_input, decision.features.get("delivery_purpose"))
    previous = plan.route_decision_id
    row = RouteDecision(id=new_uuid(), plan_id=plan.id, plan_run_id=run_id,
                        previous_id=previous, decision=decision.record(), created_at=now())
    session.add(row)
    session.flush()
    plan.route_decision_id = row.id
    old_mode = plan.execution_mode
    cache_directive = purpose_input and (request_router.cache_allowed(purpose_input) or request_router.historical_request(purpose_input))
    if decision.selected_mode and (decision.features.get("fresh") or cache_directive):
        fresh = bool(decision.features.get("fresh"))
        plan.orchestration = {**plan.orchestration, "constraints": {**plan.orchestration["constraints"], "fresh":fresh}}
    if decision.selected_mode:
        plan.execution_mode = decision.selected_mode
        features = decision.features
        plan.root_spec = {**plan.root_spec, 'harness_profile': decision.capabilities.get('profile') or
            from_legacy(decision.selected_mode).to_dict(), 'brief': {**plan.root_spec['brief'],
            'research_scope': features.get('scope', {}), 'completion': features.get('completion'),
            'constraints': plan.orchestration['constraints']}}
    plan.mode_rationale = decision.reason
    plan.orchestration = {**plan.orchestration, "routing": decision.status,
                          "candidate": decision.candidate}
    session.flush()
    kind = "route.changed" if old_mode and old_mode != plan.execution_mode else ("route.selected" if decision.selected_mode else "route.waiting")
    root.emit(session, plan.id, kind, {"route_decision_id": str(row.id), "status": decision.status,
        "previous_mode": old_mode, "execution_mode": plan.execution_mode, "reason": decision.reason})
    return row


def file_metadata(session, workspace_id, refs):
    from finance_multiagent.infrastructure.persistence.models.models import File
    require(isinstance(refs, list) and len(refs) <= 32, "invalid_argument", "附件引用须为列表")
    files = []
    for item in refs:
        public = item if isinstance(item, str) else item.get("file_id") if isinstance(item, dict) else None
        row = session.get(File, parse_id("file", public, "附件不存在"),with_for_update=True,populate_existing=True)
        require(row and row.workspace_id == workspace_id and row.removed_at is None, "not_found", "附件不存在")
        files.append({"file_id": public, "name": row.name, "size": row.size_bytes, "mime": row.mime, "sha256": row.sha256})
    return files


def admit(session, body, *, turn_id=None, classify=None):
    user = current_user(session)
    workspace = owned_workspace(session, user, body.get("workspace_id"))
    require(workspace.status == "active" and user.status == "active", "permission_denied", "研究发起人或工作区不可用")
    require(not {"source", "template", "tasks", "mode_rationale", "completion_policy"}.intersection(body),
            "invalid_argument", "请提交研究目标与约束")
    objective = body.get("objective")
    require(isinstance(objective, str) and 0 < len(objective.strip()) <= 20000,
            "invalid_argument", "请提供 1–20000 字的研究目标")
    constraints = body.get("constraints", {})
    require(isinstance(constraints, dict), "invalid_argument", "研究约束必须为对象")
    from finance_multiagent.application.delivery.results.service import delivery_requirements
    delivery = delivery_requirements(objective, constraints)
    require("no_code" not in constraints or isinstance(constraints["no_code"], bool),
            "invalid_argument", "no_code 必须为布尔值")
    if "required_memory_refs" in constraints:
        refs = constraints["required_memory_refs"]
        require(isinstance(refs,list) and len(refs)<=8 and
                all(isinstance(ref,str) and len(ref)==36 and ref.startswith("mem_") for ref in refs),
                "invalid_argument","required_memory_refs 须为最多 8 个记忆 ID")
        for ref in refs:
            parse_id("mem",ref)
    source_ids = constraints.get('source_ids')
    require(source_ids is None or isinstance(source_ids, list) and 0 < len(source_ids) <= 32
            and all(isinstance(source, str) and 0 < len(source) <= 100 for source in source_ids),
            'invalid_argument', 'source_ids 必须为连接器名称列表')
    requested = body.get("requested_mode")
    tool_execution = body.get("tool_execution")
    require(tool_execution in (None, "direct", "ptc"), "invalid_argument", "工具执行方式必须为 Direct 或 PTC")
    require(tool_execution is None or requested is None, "invalid_argument", "新执行方式与旧兼容字段不能同时指定")
    require(requested is None or isinstance(requested, str) and requested in request_router.MODES,
            "execution_mode_invalid", "请选择 Direct、Planning、PTC 或 Hybrid")
    thread_id = None
    if body.get("origin_thread_id"):
        thread_id = parse_id("th", body["origin_thread_id"])
        thread = session.get(Thread, thread_id)
        require(thread and thread.workspace_id == workspace.id, "not_found", "对话不存在")
    turn = None
    if turn_id:
        turn = session.get(Turn, turn_id)
        require(turn and turn.thread_id == thread_id and turn.workspace_id == workspace.id,
                "not_found", "来源消息不存在")
    require_admission(session, turn=turn)
    context = []
    if thread_id:
        history = session.scalars(select(Turn).where(Turn.thread_id == thread_id, Turn.status == "succeeded")
                                  .order_by(Turn.created_at.desc()).limit(5))
        context = [str((row.input_json or {}).get("content", ""))[:2000] for row in history][::-1]
    attachments = file_metadata(session, workspace.id, body.get("file_refs", []))
    inputs = {"question": objective, "attachments": attachments}
    _, spec = build_direct_plan(rationale="研究请求", inputs=inputs)
    spec['brief']['allowed_sources'] = source_ids
    spec["tool_grant"] = {"capabilities": sorted(DATA | {"files", "skill"}), "deny": []}
    if constraints.get("no_code"):
        spec["tool_grant"]["deny"].append("py.exec")
    ref = skills.selection(session, body.get("skill_refs"))
    if ref:
        skill, bundle = skills.resolve(session, ref["name"], fingerprint=ref["fingerprint"])
        require("leader" in bundle.manifest["allowed_profiles"], "skill_selection_invalid", "该技能未授权给主 Agent")
        binding = skills.bind(session, ref["name"], fingerprint=ref["fingerprint"])
        spec["skill_binding"] = binding
    stamp = now()
    plan = Plan(id=new_uuid(), workspace_id=workspace.id, origin_thread_id=thread_id,
                runtime_version=2, execution_status="PENDING", source="request",
                mode_rationale="等待路由", status="planned", title=objective[:160],
                inputs=inputs, root_spec={**spec, "initiator_id": str(user.id)},
                completion_policy={"schema_version": 1, "groups": []}, created_by="user:" + encode_id("us", user.id),
                orchestration={"constraints": constraints, "requested_mode": requested, "tool_execution": tool_execution, "context": context,
                               "routing": "pending", "phase": 1, "delivery": delivery}, created_at=stamp, updated_at=stamp)
    session.add(plan)
    session.flush()
    from finance_multiagent.application.workspaces.knowledge import attach
    for file in sorted(attachments,key=lambda item:item["file_id"]):
        attach(session,plan,file["file_id"],expected=file["sha256"])
    from finance_multiagent.shared.serialization import digest
    profile = constraints.get("research_type")
    if profile is None:
        from finance_multiagent.application.research.budget import research_type
        profile = research_type(objective)
    require(isinstance(profile,str) and 0 < len(profile) <= 80, "invalid_argument", "研究类型无效")
    policy = configured_policy(workspace, profile)
    plan.orchestration = {**plan.orchestration,"budget_policy":{"research_type":profile,"version":digest(policy),"initial":policy}}
    configure(session, plan.id, policy)
    root.emit(session, plan.id, "plan.created", {"origin_turn_id": encode_id("tu", turn_id) if turn_id else None})
    if classify is not None or (not attachments and request_router.simple_request(objective.strip())):
        decision = route_input(session, plan, classify, requested_mode=requested)
        record_decision(session, plan, decision, purpose_input=objective)
        if not decision.selected_mode:
            root.transition(session, plan, "WAITING", reason=decision.status)
    return plan

