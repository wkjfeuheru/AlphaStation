from finance_multiagent.application.operations import settings as use_cases

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import db_session, request_metadata

router = APIRouter(prefix="/api/v1")


from finance_multiagent.application.operations.settings import NoticePreferences


@router.get("/settings/notifications")
def notice_preferences(session: Session = Depends(db_session)):
    return use_cases.notice_preferences(session=session)


@router.patch("/settings/notifications")
def update_notice_preferences(body: NoticePreferences, session: Session = Depends(db_session)):
    return use_cases.update_notice_preferences(body=body, session=session)


@router.get("/settings/resources")
def resources(session: Session = Depends(db_session)):
    return use_cases.resources(session=session)


@router.get("/settings/models")
def models(session: Session = Depends(db_session)):
    return use_cases.models(session=session)


@router.get("/cost")
def cost(session: Session = Depends(db_session), workspace_id: str | None = None, group_by: str = "tier",
         start: str | None = Query(default=None, alias="from"), end: str | None = Query(default=None, alias="to"),
         cursor: str | None = None, limit: int = 100):
    return use_cases.cost(session=session, workspace_id=workspace_id, group_by=group_by, start=start, end=end, cursor=cursor, limit=limit)




@router.get("/audit-logs")
def audit_logs(actor: str | None = None, start: str | None = Query(None, alias="from"),
               end: str | None = Query(None, alias="to"), action: str | None = None,
               target_type: str | None = None, target_id: str | None = None, cursor: str | None = None,
               limit: int = 50, session: Session = Depends(db_session)):
    return use_cases.audit_logs(actor=actor, start=start, end=end, action=action, target_type=target_type, target_id=target_id, cursor=cursor, limit=limit, session=session)


from finance_multiagent.application.operations.settings import WorkspaceCaps


@router.put("/settings/resources/workspaces/{workspace_id}/budget-caps")
def set_budget_caps(workspace_id: str, body: WorkspaceCaps, request: Request, session: Session = Depends(db_session)):
    return use_cases.set_budget_caps(workspace_id=workspace_id, body=body, request=request_metadata(request), session=session)
