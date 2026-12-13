"""Application commands and queries; caller supplies request metadata and transaction."""
from finance_multiagent.application.requests import RequestMetadata
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import controls as research_controls
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.delivery.results import service as results
from finance_multiagent.application.delivery.results import exports as result_exports
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import network_admin
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record as audit
from finance_multiagent.shared.clock import now
from finance_multiagent.application.delivery.results.quality import Format
from finance_multiagent.application.delivery.results.quality import Purpose
from finance_multiagent.application.delivery.results.quality import ResultBody
from finance_multiagent.shared.errors import require


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Revision(Body):
    content: str = Field(min_length=1, max_length=8000)
    file_refs: list[str] = Field(default_factory=list, max_length=32)
    constraints: dict = Field(default_factory=dict)


class ExportRequest(Body):
    delivery_record_id: str
    format: Format


class PurposeRequest(Body):
    purpose: Purpose
    formats: list[Format] = Field(default_factory=list, max_length=4)


class Decision(Body):
    action: Literal["confirm_delivery", "set_purpose", "provide_material", "continue", "adjust_scope", "stop", "extend_budget", "approve_tool", "reject_tool"]
    expected_budget_version: str | None = None
    requested_increase: dict[str, str] | None = None
    expected_version: int = Field(ge=1)
    result_version_id: str | None = None
    content_hash: str | None = None
    purpose: Purpose | None = None
    content: str | None = Field(default=None, max_length=8000)
    comment: str | None = Field(default=None, max_length=2000)
    file_refs: list[str] = Field(default_factory=list, max_length=32)


def workspace(session, result):
    actor = current_user(session)
    owned_workspace(session, actor, encode_id("ws", result.workspace_id))
    return actor


def find(session, id):
    result = session.get(db.ResultVersion, parse_id("rv", id, "成果版本不存在"))
    require(result, "not_found", "成果版本不存在")
    actor = workspace(session, result)
    return result, session.get(Plan, result.plan_id), actor


def delivery_rows(session, result):
    return list(session.scalars(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == result.id)
                                .order_by(db.DeliveryRecord.purpose)))


def delivery_view(row):
    return {"id": encode_id("dv", row.id), "purpose": row.purpose, "required_formats": row.required,
            "status": row.status, "completed_at": row.completed_at}


def result_view(session, result, *, detail=False, batch=None):
    rows = batch['deliveries'].get(result.id, []) if batch is not None else delivery_rows(session, result)
    review = results.summarize_reviews(batch['reviews'].get(result.id, [])) if batch is not None else results.review_state(session, result.id)
    view = {"id": encode_id("rv", result.id), "logical_id": encode_id("res", result.logical_id),
        "plan_id": encode_id("pl", result.plan_id), "workspace_id": encode_id("ws", result.workspace_id),
        "version": result.version, "parent_version_id": encode_id("rv", result.parent_id) if result.parent_id else None,
        "change_summary": result.change_summary, "affected_sections": result.affected_sections,
        "review_status": review, "content_hash": result.content_hash, "created_at": result.created_at,
        "delivery_records": [delivery_view(row) for row in rows], "kind": result.body["kind"]}
    plan = batch['plans'][result.plan_id] if batch is not None else session.get(Plan, result.plan_id)
    view["title"] = plan.title
    if detail:
        try:
            evidence = results.source_manifest(session, plan, ResultBody.model_validate(result.body))
        except DomainError:
            evidence = None
        from finance_multiagent.application.research.contracts.state import checks
        from finance_multiagent.application.research.contracts.state import view as contract_view
        contract = contract_view(plan)
        view["constraint_validation"] = ({"revision": contract["revision"],
            "result_revision": result.body.get("constraint_revision"),
            "checks": checks(session, plan, result.body)} if contract and evidence is not None else None)
        view.update(body=result.body if evidence is not None else None,
                    evidence_availability="available" if evidence is not None else "restricted",
                    preview="delivered" if any(row.status == "complete" for row in rows) else "draft",
                    evidence=evidence)
    return view


def result_views(session, rows):
    if not rows:
        return []
    from collections import defaultdict
    deliveries, reviews = defaultdict(list), defaultdict(list)
    ids = [row.id for row in rows]
    for row in session.scalars(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id.in_(ids))
                              .order_by(db.DeliveryRecord.purpose)):
        deliveries[row.result_version_id].append(row)
    for ident, status in session.execute(select(db.ReviewRun.result_version_id, db.ReviewRun.status)
                                         .where(db.ReviewRun.result_version_id.in_(ids))):
        reviews[ident].append(status)
    plans = {row.id: row for row in session.scalars(select(Plan).where(Plan.id.in_({row.plan_id for row in rows})))}
    batch = dict(deliveries=deliveries, reviews=reviews, plans=plans)
    return [result_view(session, row, batch=batch) for row in rows]


def listing(workspace_id: str | None = None, purpose: Purpose | None = None, plan_id: str | None = None,
            limit: int = 30, s: Session = None, cursor: str | None = None):
    from finance_multiagent.shared.paging import decode_cursor
    from finance_multiagent.shared.paging import slice_page
    from finance_multiagent.shared.paging import typed
    require(1 <= limit <= 100, "invalid_argument", "分页大小无效")
    actor = current_user(s)
    query = select(db.ResultVersion).join(Workspace, Workspace.id == db.ResultVersion.workspace_id)
    if not network_admin(actor):
        query = query.where(Workspace.owner_id == actor.id)
    if workspace_id:
        scoped = owned_workspace(s, actor, workspace_id)
        query = query.where(db.ResultVersion.workspace_id == scoped.id)
    if plan_id:
        query = query.where(db.ResultVersion.plan_id == parse_id("pl", plan_id))
    if purpose:
        query = query.where(select(db.DeliveryRecord.id).where(db.DeliveryRecord.result_version_id == db.ResultVersion.id,
                         db.DeliveryRecord.purpose == purpose).exists())
    version = db.ResultVersion
    if cursor:
        created, ident = decode_cursor(cursor, 2)
        try:
            stamp, key = typed(created, "dt"), typed(ident, "uuid")
            require(stamp.tzinfo is not None, "invalid_argument", "分页游标无效")
        except ValueError:
            raise DomainError("invalid_argument", "分页游标无效") from None
        query = query.where((version.created_at < stamp) | ((version.created_at == stamp) & (version.id < key)))
    rows, following = slice_page(s.scalars(query.order_by(version.created_at.desc(), version.id.desc())
                                          .limit(limit + 1)), limit, ("created_at","id"))
    return {"items": result_views(s, rows), "next_cursor": following}


def versions(logical_id: str, before: int | None = None, limit: int = 30, s: Session = None):
    require(1 <= limit <= 100, "invalid_argument", "分页大小无效")
    key = parse_id("res", logical_id)
    query = select(db.ResultVersion).where(db.ResultVersion.logical_id == key)
    row = s.scalar(query.limit(1))
    require(row, "not_found", "研究成果不存在")
    workspace(s, row)
    if before is not None:
        query = query.where(db.ResultVersion.version < before)
    rows = list(s.scalars(query.order_by(db.ResultVersion.version.desc()).limit(limit + 1)))
    return {"items": result_views(s, rows[:limit]), "next_before": rows[limit-1].version if len(rows) > limit else None}


def read_version(id: str, s: Session = None):
    result, _, _ = find(s, id)
    return result_view(s, result, detail=True)


def version_evidence(id: str, s: Session = None):
    result, plan, _ = find(s, id)
    items = []
    for ref in ResultBody.model_validate(result.body).refs:
        try:
            value = results.read_evidence(s, plan, ref)
            items.append({"id": ref, "availability": "available", **{key: value[key]
                          for key in ("source", "version", "period", "as_of", "locator", "excerpt", "missing")}})
        except DomainError:
            items.append({"id": ref, "availability": "restricted"})
    return {"items": items}


def reviews(id: str, s: Session = None):
    result, _, _ = find(s, id)
    process = s.get(db.ReviewProcess, result.process_id)
    visible = source_visible(s, result)
    runs = s.scalars(select(db.ReviewRun).where(db.ReviewRun.result_version_id == result.id).order_by(db.ReviewRun.role))
    return {"review_process_id": encode_id("rp", process.id), "cycles": process.cycles, "max_cycles": process.max_cycles,
            "status": results.review_state(s, result.id), "items": [
                {"role": row.role, "cycle": row.cycle, "status": row.status, "rule_version": row.rule_version, "checks": [
                    safe_detail(visible, check.detail) for check in s.scalars(select(db.ReviewCheck)
                    .where(db.ReviewCheck.review_run_id == row.id).order_by(db.ReviewCheck.id))]} for row in runs]}


def source_visible(session, result):
    plan = session.get(Plan, result.plan_id)
    try:
        results.source_manifest(session, plan, ResultBody.model_validate(result.body))
    except DomainError:
        return False
    return True


def safe_detail(visible, detail):
    return detail if visible else {key: detail[key] for key in ("key", "outcome", "rule") if key in detail}


def findings(id: str, s: Session = None):
    result, _, _ = find(s, id)
    visible = source_visible(s, result)
    followup=s.scalar(select(db.ResultVersion).where(db.ResultVersion.process_id==result.process_id,
        db.ResultVersion.version>result.version).order_by(db.ResultVersion.version.desc()).limit(1))
    verified=followup and results.review_state(s,followup.id)=="passed"
    return {"items":[{"id":str(row.id),"severity":row.severity,"location":row.location,
        "verification":"followup_passed" if verified else "pending" if followup else "blocked" if row.severity=="blocker" else None,
        "followup_version_id":encode_id("rv",followup.id) if followup else None, **safe_detail(visible,row.detail)}
        for row in results.findings(s,result.id)]}


def revise(id: str, body: Revision, request: RequestMetadata, s: Session = None, key: str | None = None):
    result, plan, actor = find(s, id)
    next_plan, process = results.request_revision(s, result, plan, actor, body.model_dump(mode="json"),
                                                   key, request_id=request.request_id)
    s.commit()
    return {"plan_id": encode_id("pl", next_plan.id), "review_process_id": encode_id("rp", process.id)}


def export_view(session, row):
    ref = None
    if row.artifact_id:
        try:
            result_exports.check_access(session, row, release=True)
            ref = encode_id("art", row.artifact_id)
        except DomainError:
            pass
    return {"id": encode_id("ex", row.id), "delivery_record_id": encode_id("dv", row.delivery_id),
            "format": row.format, "status": row.status, "attempt": row.attempt, "error": row.error,
            "artifact_id": ref, "filename": row.filename if ref else None, **row.metadata_json}


def list_exports(id: str, s: Session = None):
    result, _, _ = find(s, id)
    rows = s.scalars(select(db.Export).join(db.DeliveryRecord, db.DeliveryRecord.id == db.Export.delivery_id)
                     .where(db.DeliveryRecord.result_version_id == result.id).order_by(db.Export.created_at))
    return {"items": [export_view(s, row) for row in rows]}


def request_export(id: str, body: ExportRequest, s: Session = None):
    result, plan, actor = find(s, id)
    plan = root.locked(s, plan.id)
    require(actor.id == results.initiator(plan), "permission_denied", "请由研究发起人申请导出")
    record = results.lock_delivery(s, parse_id("dv", body.delivery_record_id))
    require(record and record.result_version_id == result.id, "not_found", "交付记录不存在")
    require(plan.execution_status == "SUCCEEDED" and results.review_state(s, result.id) == "passed",
            "state_conflict", "结果尚未通过适用审核")
    require(not purpose_open(s, record), "state_conflict", "先明确交付用途")
    results.source_manifest(s, plan, ResultBody.model_validate(result.body), purpose=record.purpose)
    row = result_exports.enqueue(s, record, body.format, requested=True)
    if record.status != "complete" and body.format not in record.required:
        record.required = sorted({*record.required, body.format})
    s.commit()
    return export_view(s, row)


def retry(id: str, s: Session = None):
    ident = parse_id("ex", id)
    row = s.get(db.Export, ident)
    require(row, "not_found", "导出任务不存在")
    record, result, plan = result_exports.scope(s, row)
    actor = workspace(s, result)
    root.locked(s, plan.id)
    results.lock_delivery(s, record.id)
    require(actor.id == results.initiator(plan), "permission_denied", "请由研究发起人重试")
    row = s.get(db.Export, ident, with_for_update=True, populate_existing=True)
    result_exports.check_access(s, row, release=False)
    result_exports.retry(s, row)
    s.commit()
    return export_view(s, row)


def purpose_open(session, record):
    return bool(session.scalar(select(db.PendingAction.id).where(db.PendingAction.delivery_id == record.id,
        db.PendingAction.kind == "clarify_purpose", db.PendingAction.status == "pending")))


def add_delivery(id: str, body: PurposeRequest, s: Session = None):
    result, plan, actor = find(s, id)
    plan = root.locked(s, plan.id)
    require(actor.id == results.initiator(plan), "permission_denied", "请由研究发起人确认用途")
    require(plan.execution_status == "SUCCEEDED" and results.review_state(s, result.id) == "passed",
            "state_conflict", "结果尚未通过适用审核")
    existing = s.scalar(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == result.id,
                                                        db.DeliveryRecord.purpose == body.purpose))
    require(not any(purpose_open(s, row) for row in delivery_rows(s, result)),
            "state_conflict", "请先处理用途澄清事项")
    row = existing or results.new_delivery(s, result, body.purpose, sorted(set(body.formats)))
    results.prepare_delivery(s, row, result, plan)
    s.commit()
    return delivery_view(row)


def action_view(session, row):
    if row.plan_id:
        from finance_multiagent.application.research.budget import snapshot
        plan = session.get(Plan, row.plan_id)
        return {"id":encode_id("pa",row.id), "kind":row.kind, "status":row.status, "version":row.version,
                "plan_id":encode_id("pl", plan.id), "title":plan.title, "created_at":row.created_at,
                **row.detail, **snapshot(session, plan)}
    record = session.get(db.DeliveryRecord, row.delivery_id)
    result = session.get(db.ResultVersion, record.result_version_id)
    plan = session.get(Plan,result.plan_id)
    return {"id": encode_id("pa", row.id), "kind": row.kind, "status": row.status, "version": row.version,
        "delivery_record_id": encode_id("dv", record.id), "plan_id": encode_id("pl", result.plan_id),
        "title":plan.title, "result_version":result.version,
        "result_version_id": encode_id("rv", result.id), "content_hash": result.content_hash,
        "purpose": record.purpose, "created_at": row.created_at, **row.detail}


def actions(status: Literal["pending", "resolved", "cancelled"] = "pending",
            plan_id: str | None = None, result_version_id: str | None = None,
            workspace_id: str | None = None, kind: str | None = None, s: Session = None):
    actor = current_user(s)
    query = select(db.PendingAction).outerjoin(db.DeliveryRecord,db.DeliveryRecord.id==db.PendingAction.delivery_id).outerjoin(
        db.ResultVersion,db.ResultVersion.id==db.DeliveryRecord.result_version_id).join(
        Plan, Plan.id == func.coalesce(db.PendingAction.plan_id, db.ResultVersion.plan_id)).join(Workspace, Workspace.id==Plan.workspace_id).where(
        db.PendingAction.user_id==actor.id,db.PendingAction.status==status)
    from finance_multiagent.application.accounts.access import workspace_scope
    query = query.where(workspace_scope(actor))
    if kind:
        query=query.where(db.PendingAction.kind==kind)
    if workspace_id:
        query=query.where(Plan.workspace_id==owned_workspace(s,actor,workspace_id).id)
    if plan_id:
        query=query.where(Plan.id==parse_id("pl",plan_id))
    if result_version_id:
        query=query.where(db.ResultVersion.id==parse_id("rv",result_version_id))
    rows=s.scalars(query.order_by(db.PendingAction.created_at.desc()).limit(100))
    return {"items": [action_view(s, row) for row in rows]}


def find_action(s, id):
    row = s.get(db.PendingAction, parse_id("pa", id))
    require(row and row.user_id == current_user(s).id, "not_found", "待确认事项不存在")
    if row.plan_id:
        workspace(s, s.get(Plan, row.plan_id))
    else:
        record = s.get(db.DeliveryRecord, row.delivery_id)
        workspace(s, s.get(db.ResultVersion, record.result_version_id))
    return row


def read_action(id: str, s: Session = None):
    return action_view(s, find_action(s, id))


def confirmations(id: str, s: Session = None):
    result, _, _ = find(s, id)
    rows = s.scalars(select(db.Confirmation).where(db.Confirmation.result_version_id == result.id))
    return {"items": [{"purpose": row.purpose, "content_hash": row.content_hash, "decided_at": row.created_at,
                       "decided_by": encode_id("us", row.user_id)} for row in rows]}


def respond(id: str, body: Decision, request: RequestMetadata, s: Session = None):
    row = find_action(s, id)
    if row.kind == "tool_approval":
        require(body.action in {"approve_tool", "reject_tool"}, "invalid_argument", "请选择批准或拒绝工具调用")
        from finance_multiagent.application.operations.tool_approvals import decide
        decide(s, row.id, current_user(s), approved=body.action == "approve_tool",
               expected_version=body.expected_version, request_id=request.request_id)
        s.commit()
        return action_view(s, row)
    if row.plan_id:
        return budget_decision(s, row, body, request)
    record = s.get(db.DeliveryRecord, row.delivery_id)
    result, plan, actor = find(s, encode_id("rv", record.result_version_id))
    plan = root.locked(s, plan.id)
    record = results.lock_delivery(s, record.id)
    row = s.get(db.PendingAction, row.id, with_for_update=True, populate_existing=True)
    require(actor.id == results.initiator(plan), "permission_denied", "请由研究发起人处理")
    old = s.scalar(select(db.ActionResponse).where(db.ActionResponse.action_id == row.id,
                                                   db.ActionResponse.action_version == body.expected_version))
    if old:
        require(Decision.model_validate(old.payload) == body, "idempotency_conflict", "同一事项版本已有不同决定")
        return action_view(s, row)
    require(row.status == "pending" and row.version == body.expected_version, "stale_version", "待确认事项已变化")
    require(body.action in row.detail["available_actions"], "invalid_argument", "该事项不接受此操作")
    if body.action == "confirm_delivery":
        require(body.result_version_id == encode_id("rv", result.id) and body.content_hash == result.content_hash
                and body.purpose == record.purpose, "stale_version", "版本、内容哈希或用途已变化")
        require(plan.execution_status == "SUCCEEDED" and results.review_state(s, result.id) == "passed",
                "state_conflict", "适用审核未通过")
        results.source_manifest(s, plan, ResultBody.model_validate(result.body), purpose=record.purpose)
        s.add(db.Confirmation(id=new_uuid(), delivery_id=record.id, action_id=row.id, result_version_id=result.id,
                              content_hash=result.content_hash, purpose=record.purpose, user_id=actor.id, created_at=now()))
    elif body.action == "set_purpose":
        require(body.purpose is not None, "invalid_argument", "请明确用途")
        record.purpose = body.purpose
        plan.orchestration = {**plan.orchestration, "delivery": {
            **plan.orchestration["delivery"], "purpose": body.purpose, "ambiguous": False}}
    else:
        require(plan.execution_status == "WAITING", "state_conflict", "研究当前不可继续调整")
        process = s.get(db.ReviewProcess, result.process_id)
        if body.action == "stop":
            process.status = "stopped"
            root.cancel(s, plan.id, "用户停止受阻研究")
        else:
            require(row.detail.get("reason") != "budget_limit", "budget_exceeded", "请先按预算流程处理额度")
            if body.action in {"provide_material", "adjust_scope"}:
                research_controls.submit_supplement(s, plan, actor, {"content": body.content, "file_refs": body.file_refs})
            process.status = "repairing"
            plan.orchestration = {**plan.orchestration, "phase": plan.orchestration["phase"] + 1}
            root.resume(s, plan.id)
    s.add(db.ActionResponse(id=new_uuid(), action_id=row.id, action_version=row.version, actor_id=actor.id,
                            action=body.action, payload=body.model_dump(mode="json"), created_at=now()))
    row.status, row.version = "resolved", row.version + 1
    s.flush()
    root.emit(s,plan.id,"delivery.action_resolved",{"action_id":encode_id("pa",row.id),
        "result_version_id":encode_id("rv",result.id)})
    if body.action in {"confirm_delivery", "set_purpose"}:
        results.prepare_delivery(s, record, result, plan)
    audit(s, workspace_id=plan.workspace_id, actor=actor, action=f"delivery.{body.action}",
          target_type="result_version", target_id=result.id, detail={"purpose": record.purpose, "action_id": str(row.id)},
          request_id=request.request_id)
    s.commit()
    return action_view(s, row)


def budget_decision(s, row, body, request):
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.application.research import planning as dynamic_plan
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    plan = root.locked(s, row.plan_id)
    actor = current_user(s)
    require(actor.id == results.initiator(plan) and root.authorized(s,plan), "permission_denied", "当前无权处理此研究预算")
    row = s.get(db.PendingAction, row.id, with_for_update=True, populate_existing=True)
    prior = s.scalar(select(db.ActionResponse).where(db.ActionResponse.action_id==row.id,
                                                     db.ActionResponse.action_version==body.expected_version))
    if prior:
        require(prior.payload == body.model_dump(mode="json"), "idempotency_conflict", "同一事项版本已有不同决定")
        return action_view(s, row)
    require(row.status=="pending" and row.version==body.expected_version, "stale_version", "事项版本已变更")
    research_controls.authorized(s, plan, actor)
    require(body.action=="extend_budget" and body.requested_increase and (body.content or "").strip(),
            "invalid_argument", "请提供预算增量及继续执行的范围")
    budget.extend(s, plan, body.requested_increase, body.expected_budget_version)
    for task in s.scalars(select(Task).where(Task.plan_id==plan.id, Task.status=="WAITING",
                            Task.waiting_reason.in_(["quota_exceeded","budget_exceeded"]))):
        dynamic_plan.transition(s, task, "READY")
    wait_event = s.scalar(select(PlanEvent).where(PlanEvent.plan_id==plan.id,
                       PlanEvent.type=="plan.waiting").order_by(PlanEvent.seq.desc()).limit(1))
    legacy_wait = bool(wait_event and row.detail.get("resume_wait_seq")==wait_event.seq)
    if (plan.execution_status=="WAITING" and not plan.pause_requested and wait_event and
            (wait_event.payload.get("reason") in {"quota_exceeded","budget_exceeded"} or legacy_wait)):
        from finance_multiagent.application.delivery.results.review import current
        result, delivery, process = current(s,plan)
        review_wait = bool(process and (plan.orchestration or {}).get("review_budget_wait") == str(process.id))
        if legacy_wait and row.detail.get("previous_blocker") and delivery:
            from uuid import UUID
            previous = s.get(db.PendingAction, UUID(row.detail["previous_blocker"]), with_for_update=True)
            if previous and previous.status=="pending" and previous.delivery_id==delivery.id:
                previous.version += 1
                previous.status = "cancelled"
                s.flush()
                review_wait = True
        if review_wait:
            plan.orchestration = {k:v for k,v in plan.orchestration.items() if k!="review_budget_wait"}
        if review_wait and process.cycles >= process.max_cycles:
            process.status = "blocked"
            results.pending(s,delivery,plan,"resolve_blocker",{"available_actions":["provide_material","continue","adjust_scope","stop"],"reason":"review_limit"})
        else:
            if review_wait:
                process.status = "repairing"
                process.cycles += 1
                plan.orchestration = {**plan.orchestration,"phase":plan.orchestration["phase"]+1}
            root.resume(s, plan.id)
    s.add(db.ActionResponse(id=new_uuid(), action_id=row.id, action_version=row.version, actor_id=actor.id,
                            action=body.action, payload=body.model_dump(mode="json"), created_at=now()))
    row.version += 1
    row.status = "resolved"
    root.emit(s, plan.id, "budget.extended", {"action_id":encode_id("pa",row.id),"increase":body.requested_increase})
    audit(s, workspace_id=plan.workspace_id, actor=actor, action="budget.extended", target_type="plan",
          target_id=plan.id, detail={"increase":body.requested_increase}, request_id=request.request_id)
    s.commit()
    return action_view(s, row)

