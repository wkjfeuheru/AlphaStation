"""Application commands and queries; caller supplies request metadata and transaction."""
from finance_multiagent.application.requests import RequestMetadata
from finance_multiagent.application.accounts.access import workspace_scope
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_multiagent.infrastructure.persistence.pagination import paginate
from finance_multiagent.application.delivery.artifact_views import owned_artifact
from finance_multiagent.application.delivery.artifact_views import artifact_view
from finance_multiagent.application.operations.approval_views import brief
from finance_multiagent.application.accounts.access import owned_plan as owned
from finance_multiagent.shared.serialization import iso
from finance_multiagent.application.provenance.queries import provenance_body
from finance_multiagent.infrastructure.persistence.models.approvals import Approval
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.auth import account_mode
from finance_multiagent.application.research import plans
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.application.delivery.reports.workflow import bound_material
from finance_multiagent.application.delivery.reports.workflow import default_assignee
from finance_multiagent.application.delivery.reports.workflow import eligible_approver
from finance_multiagent.application.delivery.reports.workflow import report_metadata
from finance_multiagent.application.delivery.reports.workflow import verify_pair
from finance_multiagent.application.delivery.reports.reports import FINAL
from finance_multiagent.application.delivery.reports.reports import QUALITATIVE_SCHEMA


def visible(s):
    return (
        select(Approval)
        .join(Workspace, Workspace.id == Approval.workspace_id)
        .where(workspace_scope(current_user(s)) | (Approval.assignee_id == current_user(s).id))
    )


def needs_repair(user):
    scope = workspace_scope(user) | (Approval.assignee_id == user.id)
    stale = Approval.due_at < now()
    repair = scope & stale
    if account_mode() and eligible_approver(user):
        eligible_ids = select(User.id).where(
            User.status == "active", User.role.in_(["approver", "admin"]), User.id != LOCAL_USER_ID
        )
        repair |= scope & (Approval.assignee_id.is_(None) | Approval.assignee_id.not_in(eligible_ids))
    return repair


def find(s, public):
    row = s.scalar(visible(s).where(Approval.id == parse_id("apr", public)))
    require(row, "not_found", "审批不存在")
    p = plans.locked(s, row.plan_id)
    row = s.scalar(visible(s).where(Approval.id == row.id).with_for_update(of=Approval)
                   .execution_options(populate_existing=True))
    require(row, "not_found", "审批不存在")
    expire(s, p, row)
    repair_assignee(s, p, row)
    return p, row


def expire(s, p, a):
    if a.status == "pending" and a.due_at and now() > a.due_at:
        a.status, a.updated_at = "expired", now()
        plans.event(s, p, "approval.expired", {"approval_id": encode_id("apr", a.id)})
        return True
    return False


def repair_assignee(s, plan, approval):
    if not account_mode() or approval.status != "pending" or approval.superseded_by:
        return
    if approval.assignee_id and eligible_approver(s.get(User, approval.assignee_id)):
        return
    assignee = default_assignee(s, s.get(Workspace, approval.workspace_id).owner_id)
    if approval.assignee_id == assignee:
        return
    approval.assignee_id, approval.updated_at = assignee, now()
    plans.event(s, plan, "approval.reassigned", {
        "approval_id": encode_id("apr", approval.id),
        "assignee_id": encode_id("us", assignee) if assignee else None,
        "reason": "assignee_no_longer_eligible",
    })


def view(s, a):
    from finance_multiagent.infrastructure.persistence.models.models import Plan

    row = s.get(Artifact, a.artifact_id)
    user = s.get(User, a.assignee_id) if a.assignee_id else None
    run = s.get(TaskRun, a.task_run_id)
    plan = s.get(Plan, a.plan_id)
    ports = ((run.resolved_inputs or {}).get("ports") or {}) if run else {}
    sub = ports.get("submitted")
    metadata = {}
    if plan is not None and isinstance(sub, dict) and (
        "metadata" in sub or isinstance(sub.get("draft"), dict)
    ):
        metadata = report_metadata(s, plan, sub)
        if not isinstance(metadata, dict):
            metadata = {}
    return {
        **brief(a, row.sha256 if row else None),
        "title": metadata.get("title"),
        "ticker": metadata.get("ticker"),
        "workspace_id": encode_id("ws", a.workspace_id),
        "task_run_id": encode_id("tr", a.task_run_id),
        "gate_summary": a.gate_summary,
        "review_verdict": ports.get("review_verdict"),
        "summary": a.summary,
        "risk": a.risk,
        "question": a.question,
        "comment": a.comment,
        "decision": a.decision,
        "assignee": {"id": encode_id("us", user.id), "display_name": user.display_name} if user else None,
        "decided_by": encode_id("us", a.decided_by) if a.decided_by else None,
        "updated_at": iso(a.updated_at),
        "decided_at": iso(a.decided_at),
        "superseded_by": encode_id("apr", a.superseded_by) if a.superseded_by else None,
    }


def approvals(
    plan_id: str | None = None,
    thread_id: str | None = None,
    status: str | None = None,
    assignee: str | None = None,
    overdue: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = None,
):
    user = current_user(s)
    q = visible(s)
    updates = select(Approval).join(Workspace, Workspace.id == Approval.workspace_id).where(
        Approval.status == "pending", Approval.superseded_by.is_(None), needs_repair(user),
    )
    if thread_id:
        from finance_multiagent.infrastructure.persistence.models.models import Plan

        match_thread = Plan.origin_thread_id == parse_id("th", thread_id)
        q = q.join(Plan, Plan.id == Approval.plan_id).where(match_thread)
        updates = updates.join(Plan, Plan.id == Approval.plan_id).where(match_thread)
    if plan_id:
        match_plan = Approval.plan_id == owned(s, plan_id).id
        q = q.where(match_plan)
        updates = updates.where(match_plan)
    for candidate in list(s.scalars(updates.order_by(Approval.plan_id, Approval.id))):
        plan = plans.locked(s, candidate.plan_id)
        a = s.get(Approval, candidate.id, with_for_update=True, populate_existing=True)
        if a is not None and not a.superseded_by:
            expire(s, plan, a)
            repair_assignee(s, plan, a)
    if assignee:
        q = q.where(
            Approval.assignee_id == (current_user(s).id if assignee == "me" else parse_id("us", assignee))
        )
    status = "expired" if overdue else (status or (None if plan_id else "pending"))
    if status and status != "all":
        q = q.where(Approval.status == status)
    result = paginate(s, q, Approval.id, cursor, limit, lambda a: view(s, a), True)
    s.commit()
    return result


def detail(approval_id: str, s: Session = None):
    _, a = find(s, approval_id)
    result = view(s, a)
    s.commit()
    return result


def pending(s, a):
    if a.status == "expired":
        s.commit()
        require(False, "approval_expired", "审批已过期")
    require(a.status == "pending" and not a.superseded_by, "approval_not_pending", "审批状态已变更")


def audit(s, a, actor, action, req, detail):
    record(
        s,
        workspace_id=a.workspace_id,
        actor=actor,
        action=action,
        target_type="approval",
        target_id=a.id,
        detail=detail,
        request_id=req.request_id,
    )


def decide(approval_id: str, body: dict, request: RequestMetadata, s: Session = None):
    p, a = find(s, approval_id)
    actor = current_user(s)
    require(
        eligible_approver(actor) and actor.id == a.assignee_id, "forbidden", "仅指派的审批人可决策"
    )
    pending(s, a)
    decision, comment = body.get("decision"), body.get("comment")
    require(
        decision in {"approve", "reject"} and isinstance(comment, str) and comment.strip(),
        "invalid_argument",
        "需要决策及批注",
    )
    task = s.get(Task, a.task_id)
    run = s.get(TaskRun, a.task_run_id)
    require(task is not None and run is not None, "approval_not_pending", "审批关联的任务已缺失")
    ports = ((run.resolved_inputs or {}).get("ports") or {})
    sub = ports.get("submitted")
    require(
        isinstance(sub, dict) and isinstance(sub.get("draft"), dict),
        "approval_not_pending",
        "审批缺少冻结提交",
    )
    require(
        p.status == "waiting"
        and p.waiting_reason == "approval"
        and task.status == "WAITING"
        and task.current_task_run_id == run.id
        and run.status == "waiting",
        "approval_not_pending",
        "计划未等待当前审批",
    )
    draft, _ = verify_pair(s, p, sub)
    require(
        draft.id == a.artifact_id and draft.version == a.artifact_version,
        "render_binding_mismatch",
        "审批版本不符",
    )
    qc = ports.get("qc_verdict") or {}
    if decision == "approve" and qc.get("qualitative_schema") != QUALITATIVE_SCHEMA:
        a.status, a.updated_at = "cancelled", now()
        p.waiting_reason = task.waiting_reason = "needs_attention"
        reason = "旧版草稿需要重新编译并校验事实引用"
        plans.event(s, p, "approval.cancelled", {"approval_id": approval_id, "reason": reason})
        audit(s, a, actor, "approval.cancel", request, {"reason": reason})
        s.commit()
        require(False, "approval_not_pending", reason)
    render = None
    if decision == "approve":
        render = s.scalar(select(Task).where(Task.plan_id == p.id, Task.task_key == "render"))
        require(render is not None, "conflict", "找不到渲染任务")
    stamp = now()
    a.status = "approved" if decision == "approve" else "rejected"
    a.decision, a.comment, a.decided_by, a.decided_at, a.updated_at = (
        decision,
        comment.strip(),
        actor.id,
        stamp,
        stamp,
    )
    payload = {
        "approval_id": approval_id,
        "status": a.status,
        "decided_by": encode_id("us", actor.id),
        "artifact_version": draft.version,
        "decision": decision,
        "comment": a.comment,
        **sub["draft"],
    }
    plans.event(s, p, "approval.decided", payload)
    resume = None
    if decision == "approve":
        from finance_multiagent.infrastructure.events.outbox import enqueue

        enqueue(s, "approval.resume", {**payload, "plan_id": encode_id("pl", p.id)})
        run.output_ports = {
            "approval": {"approval_id": approval_id, "artifact_version": draft.version, **sub["draft"]}
        }
        run.status, run.ended_at = "succeeded", stamp
        task.status, task.waiting_reason, task.ended_at = "SUCCEEDED", None, stamp
        p.status, p.waiting_reason = "running", None
        resume = {"type": "plan_executor", "render_task_id": encode_id("tk", render.id)}
        plans.event(s, p, "plan.resumed", payload)
    else:
        p.waiting_reason = task.waiting_reason = "needs_attention"
        plans.event(s, p, "plan.waiting", {"waiting_reason": "needs_attention", **payload})
    audit(s, a, actor, "approval.decide", request, payload)
    result = {
        "approval": view(s, a),
        "plan": {"id": encode_id("pl", p.id), "status": p.status, "waiting_reason": p.waiting_reason},
        "resume": resume,
    }
    s.commit()
    return result


def reassign(approval_id: str, body: dict, request: RequestMetadata, s: Session = None):
    _, a = find(s, approval_id)
    require(current_user(s).role == "admin", "forbidden", "需要管理员身份")
    pending(s, a)
    actor = s.get(User, parse_id("us", body.get("assignee_id")))
    require(
        eligible_approver(actor),
        "invalid_argument",
        "无法指派该用户",
    )
    if body.get("due_at"):
        try:
            due = datetime.fromisoformat(body["due_at"])
            require(due.tzinfo and due > now(), "invalid_argument", "期限须晚于当前时间")
        except (ValueError, TypeError):
            require(False, "invalid_argument", "审批期限无效")
        a.due_at = due
    a.assignee_id, a.updated_at = actor.id, now()
    from finance_multiagent.application.operations.notifications import notify
    notify(s,actor.id,"info","点评待审批",a.question,"#/approvals/"+approval_id)
    audit(s, a, current_user(s), "approval.reassign", request, body)
    s.commit()
    return view(s, a)


def cancel(approval_id: str, request: RequestMetadata, s: Session = None):
    p, a = find(s, approval_id)
    owned(s, encode_id("pl",p.id))
    pending(s, a)
    a.status, a.updated_at = "cancelled", now()
    p.waiting_reason = s.get(Task, a.task_id).waiting_reason = "needs_attention"
    plans.event(s, p, "approval.cancelled", {"approval_id": approval_id})
    audit(s, a, current_user(s), "approval.cancel", request, {})
    s.commit()
    return view(s, a)


def chain(
    artifact_id: str,
    request: RequestMetadata,
    download: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = None,
):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord

    row = owned_artifact(s, artifact_id)
    require(
        row.plan_id and row.task_run_id and row.kind in {"draft", "report_json", *FINAL},
        "provenance_incomplete",
        "没有冻结的点评引用链",
    )
    p = s.get(Plan, row.plan_id)
    run = s.get(TaskRun, row.task_run_id)
    sub = (run.output_ports or {}).get("submitted") or run.resolved_inputs["ports"].get("submitted")
    require(sub, "provenance_incomplete", "没有冻结的点评引用链")
    _, doc = verify_pair(s, p, sub, current=False)
    facts, evidence, records = bound_material(s, p.id, sub)
    if not download:
        return paginate(
            s,
            select(ProvenanceRecord).where(ProvenanceRecord.id.in_([r.id for r in records])),
            ProvenanceRecord.id,
            cursor,
            limit,
            provenance_body,
            True,
        )
    from finance_multiagent.application.delivery.artifact_views import assert_exportable
    from finance_multiagent.application.delivery.artifact_views import audit_export

    assert_exportable(s, row, True)
    audit_export(s, row, request.request_id)
    result = {
        "artifact": artifact_view(row),
        "claims": doc["claims"],
        "qualitative_claims": doc.get("qualitative_claims", []),
        "facts": facts,
        "evidence": evidence,
        "provenance": [provenance_body(r) for r in records],
    }
    s.commit()
    return result

