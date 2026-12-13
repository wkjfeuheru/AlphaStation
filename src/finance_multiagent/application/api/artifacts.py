"""Artifact browsing, version history and downloads."""
from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_multiagent.application.api.deps import DB, request_id
from finance_multiagent.infrastructure.persistence.pagination import paginate
from finance_multiagent.application.delivery.artifact_views import artifact_view
from finance_multiagent.application.delivery.artifact_views import report_fields
from finance_multiagent.application.delivery.artifact_views import owned_artifact
from finance_multiagent.application.delivery.artifact_views import assert_exportable
from finance_multiagent.application.delivery.artifact_views import audit_export
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import network_admin
from finance_multiagent.application.accounts.access import workspace_scope
from finance_multiagent.application.accounts.access import owned_plan as owned
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact

router = APIRouter(prefix="/api/v1")


@router.get("/plans/{plan_id}/artifacts")
@router.get("/workspaces/{workspace_id}/artifacts")
@router.get("/artifacts")
def artifacts(
    is_current: bool | None = None,
    plan_id: str | None = None,
    workspace_id: str | None = None,
    kind: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    query = (
        select(Artifact)
        .join(Workspace, Workspace.id == Artifact.workspace_id)
        .where(workspace_scope(current_user(s)))
    )
    if plan_id:
        query = query.where(Artifact.plan_id == owned(s, plan_id).id)
    if workspace_id:
        query = query.where(Artifact.workspace_id == owned_workspace(s, current_user(s), workspace_id).id)
    if kind:
        query = query.where(Artifact.kind == kind)
    if is_current is not None:
        query = query.where(Artifact.is_current == is_current)
    return paginate(
        s, query, Artifact.id, cursor, limit, lambda a: {**artifact_view(a), **report_fields(s, a)}, True
    )



@router.get("/artifacts/{artifact_id}")
def artifact(artifact_id: str, s: Session = DB):
    row = owned_artifact(s, artifact_id)
    return {**artifact_view(row), **report_fields(s, row)}



@router.get("/artifacts/{artifact_id}/versions")
def artifact_versions(artifact_id: str, cursor: str | None = None, limit: int = 50, s: Session = DB):
    row = owned_artifact(s, artifact_id)
    query = select(Artifact).where(
        Artifact.workspace_id == row.workspace_id, Artifact.logical_id == row.logical_id
    )
    user=current_user(s)
    workspace=s.get(Workspace,row.workspace_id)
    if workspace.owner_id!=user.id and not network_admin(user):
        from finance_multiagent.infrastructure.persistence.models.approvals import Approval
        query=query.where(Artifact.id.in_(select(Approval.artifact_id).where(Approval.assignee_id==user.id)))
    return paginate(s, query, Artifact.version, cursor, limit, artifact_view, True)



@router.get("/artifacts/{artifact_id}/content")
def artifact_content(artifact_id: str, request: Request, download: bool = False, s: Session = DB):
    row = owned_artifact(s, artifact_id)
    export = assert_exportable(s, row, download)
    raw = read_artifact(row)
    headers = {}
    if download:
        suffix = {
            "draft": "md",
            "final_md": "md",
            "final_docx": "docx",
            "final_pdf": "pdf",
            "report_json": "json",
        }.get(row.kind, "bin")
        filename = export.filename if export else f"{row.kind}-v{row.version}.{suffix}"
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        audit_export(s, row, request_id(request))
        s.commit()
    return Response(
        raw,
        media_type=row.mime,
        headers={
            **headers,
            "ETag": f'"sha256:{row.sha256}"',
            "X-Artifact-Id": artifact_id,
            "X-Artifact-Version": str(row.version),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )
