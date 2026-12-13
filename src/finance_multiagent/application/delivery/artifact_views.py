"""Shared artifact authorization, export policy and response fields."""
from sqlalchemy import select
from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.errors import require


def report_fields(s, row):
    from finance_multiagent.infrastructure.persistence.models.approvals import Approval
    from finance_multiagent.application.delivery.reports.reports import FINAL
    from finance_multiagent.application.delivery.reports.workflow import report_metadata

    if row.kind not in {"draft", "report_json", *FINAL}:
        return {}
    run = s.get(TaskRun, row.task_run_id)
    ports = ((run.resolved_inputs or {}).get("ports") or {}) if run else {}
    sub = ((run.output_ports or {}).get("submitted") if run else None) or ports.get("submitted")
    if not (
        isinstance(sub, dict)
        and isinstance(sub.get("draft"), dict)
        and isinstance(sub.get("report_json"), dict)
    ):
        return {"exportable": False}
    draft_id = parse_id("art", sub["draft"]["artifact_id"])
    a = s.scalar(
        select(Approval).where(Approval.artifact_id == draft_id).order_by(Approval.created_at.desc()).limit(1)
    )
    render = s.scalar(select(Task).where(Task.plan_id == row.plan_id, Task.task_key == "render"))
    rendered = None
    if a and a.status == "approved" and not a.superseded_by and render and render.status == "SUCCEEDED":
        rr = s.get(TaskRun, render.current_task_run_id)
        rr_ports = ((rr.resolved_inputs or {}).get("ports") or {}) if rr else {}
        if rr and rr.status == "succeeded" and rr_ports.get("submitted") == sub:
            rendered = rr.output_ports
    plan = s.get(Plan, row.plan_id)
    metadata = report_metadata(s, plan, sub) if plan is not None else {
        "title": None, "ticker": None, "as_of": None,
    }
    return {
        **metadata,
        "approval_id": encode_id("apr", a.id) if a else None,
        "approval_status": a.status if a else None,
        "compiled_artifact_id": sub["report_json"]["artifact_id"],
        "exportable": bool(rendered and row.is_current),
        "final_artifacts": rendered or {},
    }



def assert_exportable(s, row, download):
    from finance_multiagent.application.delivery.reports.reports import FINAL
    from finance_multiagent.application.provenance.evidence import require_artifact_access
    from finance_multiagent.application.delivery.results.exports import artifact_access

    require_artifact_access(s,row,"export" if download else "read")
    export = artifact_access(s, row)

    if row.kind in FINAL or (download and row.kind in {"draft", "report_json"}):
        require(report_fields(s, row).get("exportable"), "artifact_not_exportable", "此版本尚未获批并完成渲染")
    return export



def audit_export(s, row, request_id):
    record(
        s,
        workspace_id=row.workspace_id,
        actor=current_user(s),
        action="artifact.export",
        target_type="artifact",
        target_id=row.id,
        detail={"version": row.version, "sha256": row.sha256},
        request_id=request_id,
    )



def artifact_view(row):
    return {
        "id": encode_id("art", row.id),
        "workspace_id": encode_id("ws", row.workspace_id),
        "plan_id": encode_id("pl", row.plan_id) if row.plan_id else None,
        "task_id": encode_id("tk", row.task_id) if row.task_id else None,
        "logical_id": row.logical_id,
        "kind": row.kind,
        "version": row.version,
        "is_current": row.is_current,
        "mime": row.mime,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "created_at": iso(row.created_at),
    }



def owned_artifact(s, public):
    row = s.get(Artifact, parse_id("art", public))
    require(row, "not_found", "产物不存在")
    user = current_user(s)
    if row.kind in {"draft","report_json"}:
        from finance_multiagent.infrastructure.persistence.models.approvals import Approval
        assigned = select(Approval.id).join(Artifact,Artifact.id==Approval.artifact_id).where(
            Approval.assignee_id==user.id,Artifact.task_run_id==row.task_run_id,Artifact.plan_id==row.plan_id)
        if s.scalar(assigned.limit(1)):
            return row
    owned_workspace(s,user,encode_id("ws",row.workspace_id))
    return row
