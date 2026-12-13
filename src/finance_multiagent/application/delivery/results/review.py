"""Finalize research through durable review and bounded correction using the root lease."""
from uuid import UUID

from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.delivery.results import service as delivery
from finance_multiagent.application.delivery.results import quality as quality
from finance_multiagent.application.research import root_state as root

RESULT_INSTRUCTIONS = (
    "问财数字只使用 financial_facts 中的可核验字段。每个 fact 的 evidence 填该行 ev_，value_field 填 field_id，"
    "subject 填完整证券代码，period 用 YYYY-MM-DD，value 用十进制字符串，unit、currency 原样复制。"
    "text 和 summary 使用相同句式，每句仅一个数值，写全代码、日期、指标名、复权方式、数值和单位。"
    "简单行情问答只需 kind、summary、claims。每个数值分句与对应 claim.text 保持完全一致。"
    "只写已绑定的指标，局限说明和来源说明不要重复未核验的数字，不要附带其他行情。"
    "不得将前后复权价用作不复权收盘价。最新价缺少数据日期时查询最近已收盘的交易日和不复权收盘价并标明日期。"
    "金融计算声明用 calculation_input_bindings 有序列出每个 {evidence_ref,field_id}，evidence 列出所有输入 ev_。"
    "百分比变化按基期、本期顺序。calculation 填 calc_ 加 execution_id，calculation_output 填本次 JSON 产物 art_，"
    "calculation_output_field 填实际数值键。不要同时填写旧 calculation_inputs 或 calculation_fields。"
    "结束前提交结构化结果。正文含数值、事实、计算或分析结论时逐项填写 claims，引用真实 ev_/prv_ "
    "并给出对应主体、期间、单位和数字字段。表格行引用对应的 claim 和证据。"
    "每个含数值的分句写清对应标的、期间及单位，多标的比较分句陈述，表格用 column_claims 绑定数值列。"
    "报告按任务组织章节，并填写数据截止、假设和局限。引用不存在或必要证据不足时继续研究或提交缺口。"
    "若宿主 research_contract 含精确条件，返回当前 constraint_revision、constraint_hash，以及全部结果对象 constraint_subjects。"
    "constraint_bindings 逐条件、逐对象绑定 evidence_ref 和原始 value 内的 JSON pointer；字段必须与条件 field 精确一致。"
    "不得编造单位、标的或通过状态；缺证时继续研究。引用条件以宿主当前版本为准，背景摘要不可修改条件。"
    "可精确复算的算术使用 decimal-add.v1、decimal-subtract.v1、decimal-multiply.v1、"
    "decimal-divide.v1、decimal-mean.v1 或 decimal-percent_change.v1，绑定实际沙箱产物字段与冻结输入。"
)


def current(session, plan):
    config = (plan.orchestration or {}).get("delivery") or {}
    if not config.get("candidate"):
        return None, None, None
    result = session.get(db.ResultVersion, UUID(config["candidate"]))
    record = session.scalar(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == result.id,
                                                            db.DeliveryRecord.purpose == config["purpose"]))
    return result, record, session.get(db.ReviewProcess, result.process_id)


def proposal_feedback(session, plan):
    result, record, process = current(session, plan)
    if result is None:
        return None
    return {"result_version_id": encode_id("rv", result.id), "cycle": process.cycles, "status": process.status,
            "findings": [{"severity": finding.severity, "location": finding.location, **finding.detail}
                         for finding in delivery.findings(session, result.id)][:30]}


def _set_candidate(plan, result):
    plan.orchestration = {**plan.orchestration, "delivery": {**plan.orchestration["delivery"],
                                                           "candidate": str(result.id)}}


def _blocked(session, owner, plan, process, result, record, checkpoint=None):
    from finance_multiagent.infrastructure.persistence.execution_budget import account
    from finance_multiagent.infrastructure.persistence.execution_budget import check_time
    permitted = True
    try:
        check_time(session, plan)
        for dimension in ("tokens", "cost_cny"):
            row = account(session, plan.id, dimension)
            permitted &= row.limit_amount is not None and row.spent + row.held < row.limit_amount
    except DomainError:
        permitted = False
    if not permitted:
        process.status = "blocked"
        plan.orchestration = {**plan.orchestration, "review_budget_wait":str(process.id)}
        root.wait(session, owner, "budget_exceeded")
        return
    if process.cycles >= process.max_cycles:
        process.status = "blocked"
        delivery.pending(session, record, plan, "resolve_blocker",
            {"available_actions": ["provide_material", "continue", "adjust_scope", "stop"],
             "reason": "review_limit"})
        root.wait(session, owner, "quality_blocked")
        return
    process.cycles += 1
    process.status = "repairing"
    plan.orchestration = {**plan.orchestration, "phase": plan.orchestration["phase"] + 1}
    _, run = root.guard(session, owner)
    run.checkpoint_id = checkpoint
    root.emit(session, plan.id, "review.repair_started", {"cycle": process.cycles,
        "result_version_id": encode_id("rv", result.id)})
    root.wait(session, owner, "quality_repair")
    root.resume(session, plan.id)


def start_review(session, owner, plan, run, body, *, usage=None, checkpoint=None, outputs=None):
    from finance_multiagent.application.research.orchestration import park
    from finance_multiagent.application.research.orchestration import observations
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.delivery.artifacts import write_artifact
    from finance_multiagent.application.research.root_worker import spec

    config = plan.orchestration["delivery"]
    if config.get("required_kind") and body.kind != config["required_kind"]:
        body = body.model_copy(update={"kind": config["required_kind"]})

    from finance_multiagent.application.compat.profiles import profile_for_plan
    if body.needs_review and not profile_for_plan(plan).delegate:
        from finance_multiagent.application.research.orchestration import reroute
        from finance_multiagent.application.research.routing import Features
        run.output_ports, run.checkpoint_id, run.usage_json = {"candidate": body.model_dump(mode="json")}, checkpoint, usage
        session.flush()
        reroute(session, owner, Features(intent="result_quality", scope={}, completion="复核已有研究结果",
            dynamic=True, programmatic=profile_for_plan(plan).ptc, missing=[], reason="结果包含研究推断、建模或正式报告"))
        return
    result, record, process = delivery.add_version(session, plan, run, body)
    _set_candidate(plan, result)
    # Selected routes are durable. A later coordination-only route can omit the original data need.
    fact_routes = select(RouteDecision.id).where(
        RouteDecision.plan_id == plan.id,
        RouteDecision.decision["status"].as_string() == "selected",
        RouteDecision.decision["features"]["requirements"][0].as_string().is_not(None),
    )
    require_fact = session.scalar(select(fact_routes.exists()))
    blocked = delivery.hard_review(session, plan, result, process, body, require_fact=require_fact)
    if blocked:
        _blocked(session, owner, plan, process, result, record, checkpoint)
        return
    if not body.needs_review:
        delivery.complete_execution(session, owner, plan, result, record, process, body,
                                    usage=usage, checkpoint=checkpoint, outputs=outputs)
        return
    previous = session.get(db.ResultVersion, result.parent_id) if result.parent_id else None
    impact = quality.review_impact(quality.ResultBody.model_validate(previous.body) if previous else None, body)
    if previous and impact["scope"] == "presentation" and delivery.review_state(session, previous.id) == "passed":
        prior_roles = list(session.scalars(select(db.ReviewRun).where(db.ReviewRun.result_version_id == previous.id,
                                                                    db.ReviewRun.role.in_(["reviewer", "risk"]))))
        if len(prior_roles) == 2:
            for prior in prior_roles:
                copied = delivery.record_review(session, result, process, prior.role, "passed",
                    version=f"presentation-reuse:{previous.id}", task_id=prior.task_id)
                copied.task_run_id = prior.task_run_id
            delivery.complete_execution(session, owner, plan, result, record, process, body,
                usage=usage, checkpoint=checkpoint, outputs=outputs)
            return
    # Review tasks use the frozen candidate, with scoped read-only materials and no decision authority.
    hard = list(session.scalars(select(db.ReviewCheck.detail).join(db.ReviewRun,
        db.ReviewRun.id == db.ReviewCheck.review_run_id).where(db.ReviewRun.result_version_id == result.id)))
    artifact = write_artifact(session, plan, spec(plan), run, f"review/{result.id}",
        {"version": encode_id("rv", result.id), "hash": result.content_hash, "result": result.body, "hard_checks": hard,
         "review_scope": impact},
        kind="analysis")
    materials = [artifact["artifact_id"], *body.refs[:31]]
    for role in ("reviewer", "risk"):
        goal = (f"审核冻结结果 {encode_id('rv', result.id)}，内容哈希 {result.content_hash}。"
                "读取第一项产物，next_offset 非空时使用该偏移继续读取，与冻结证据独立核对。返回 findings 和 reviewed_hash；"
                "根据 review_scope 判断复核范围，发现额外影响时扩大复核。证据不足或上下文缺失时提交 missing。")
        dispatch = subagents.dispatch(session, owner,
            {"role_id": role, "base_version": plan.plan_version, "goal": goal,
             "input_refs": materials, "expected_outputs": ["summary"], "task_grant": {"deny": ["artifact.write"]}},
            request_id=f"review:{result.id}:{role}")
        from finance_multiagent.shared.ids import decode_id
        task_id = decode_id("tk", dispatch["task_id"])
        delivery.record_review(session, result, process, role, "pending", version=dispatch["role_version"], task_id=task_id)
    run.usage_json = usage
    park(session, owner, reason="dependencies", checkpoint=checkpoint, observed=observations(session, plan))
    root.emit(session, plan.id, "review.started", {"result_version_id": encode_id("rv", result.id)})


def after_review(session, owner, plan, *, checkpoint=None):
    from finance_multiagent.application.research.orchestration import observations
    from finance_multiagent.application.research.orchestration import park
    from finance_multiagent.application.research.orchestration import ready_to_finish
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import planning as dynamic_plan
    result, record, process = current(session, plan)
    if not result or process.status != "reviewing":
        return False
    rows = list(session.scalars(select(db.ReviewRun).where(db.ReviewRun.result_version_id == result.id,
                                                         db.ReviewRun.role.in_(["reviewer", "risk"]))))
    if not rows:
        return False
    tasks = {row.id: session.get(Task, row.task_id) for row in rows}
    if any(task and task.status not in {"SUCCEEDED", "FAILED", "CANCELLED", "WAITING"} for task in tasks.values()):
        park(session, owner, reason="dependencies", checkpoint=checkpoint, observed=observations(session, plan))
        return True
    if any(task and task.status == "WAITING" and task.waiting_reason in
           {"sandbox_queued", "sandbox_export_pending", "sandbox_interrupted"} for task in tasks.values()):
        park(session, owner, reason="dependencies", checkpoint=checkpoint, observed=observations(session, plan))
        return True
    for row in rows:
        task = tasks[row.id]
        task_run = session.get(TaskRun, task.current_task_run_id) if task and task.current_task_run_id else None
        value = (task_run.output_ports or {}).get("result", {}) if task_run else {}
        row.task_run_id = task_run.id if task_run else None
        if task and task.status == "WAITING" and not branch_runtime.unresolved(session, task):
            dynamic_plan.cancel_branch(session, plan.id, task.id, reason="审核任务已形成失败记录")
        if not task or task.status != "SUCCEEDED" or value.get("reviewed_hash") != result.content_hash or value.get("missing"):
            row.status = "failed"
            delivery.add_finding(session, row, "blocker", row.role, reason="审核未形成有效的同版本结果")
            continue
        found = value.get("findings", [])
        for check in value.get("checks", []):
            if check.get("outcome") in {"mismatch", "unverifiable"}:
                found = [*found, {"severity":"blocker", "location":check.get("ref") or "reviewer",
                    "reason":"审核工具未能核验冻结材料", "evidence":[check["ref"]], "suggestion":"复核对应事实或计算输入"}]
        row.status = "blocked" if any(entry["severity"] == "blocker" for entry in found) else "passed"
        for entry in found:
            delivery.add_finding(session, row, entry["severity"], entry["location"],
                reason=entry["reason"], evidence=entry["evidence"], suggestion=entry["suggestion"])
    session.flush()
    # A new requirement must be observed before publication, including arrivals during review.
    pending_input = observations(session, plan)["supplements"]
    if pending_input or not ready_to_finish(session, plan):
        process.status = "repairing"
        plan.orchestration = {**plan.orchestration, "phase": plan.orchestration["phase"] + 1}
        root.wait(session, owner, "new_requirements")
        root.resume(session, plan.id)
        return True
    if delivery.review_state(session, result.id) != "passed":
        _blocked(session, owner, plan, process, result, record, checkpoint)
    else:
        body = quality.ResultBody.model_validate(result.body)
        # Re-read current access and perform the final complete deterministic validation before publishing.
        try:
            delivery.source_manifest(session, plan, body)
        except DomainError:
            hard = session.scalar(select(db.ReviewRun).where(db.ReviewRun.result_version_id == result.id,
                                                            db.ReviewRun.role == "hard"))
            hard.status = "blocked"
            delivery.add_finding(session, hard, "blocker", "evidence", reason="审核期间证据访问权限已变化")
            _blocked(session, owner, plan, process, result, record, checkpoint)
        else:
            delivery.complete_execution(session, owner, plan, result, record, process, body)
    return True
