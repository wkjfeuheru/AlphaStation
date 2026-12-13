from finance_multiagent.application.operations import approvals as use_cases
from fastapi import APIRouter, Request
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import DB, request_metadata

router = APIRouter(prefix="/api/v1")














@router.get("/approvals")
@router.get("/plans/{plan_id}/approvals")
def approvals(
    plan_id: str | None = None,
    thread_id: str | None = None,
    status: str | None = None,
    assignee: str | None = None,
    overdue: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    return use_cases.approvals(plan_id=plan_id, thread_id=thread_id, status=status, assignee=assignee, overdue=overdue, cursor=cursor, limit=limit, s=s)


@router.get("/approvals/{approval_id}")
def detail(approval_id: str, s: Session = DB):
    return use_cases.detail(approval_id=approval_id, s=s)






@router.post("/approvals/{approval_id}/decision")
def decide(approval_id: str, body: dict, request: Request, s: Session = DB):
    return use_cases.decide(approval_id=approval_id, body=body, request=request_metadata(request), s=s)


@router.post("/approvals/{approval_id}/reassign")
def reassign(approval_id: str, body: dict, request: Request, s: Session = DB):
    return use_cases.reassign(approval_id=approval_id, body=body, request=request_metadata(request), s=s)


@router.post("/approvals/{approval_id}/cancel")
def cancel(approval_id: str, request: Request, s: Session = DB):
    return use_cases.cancel(approval_id=approval_id, request=request_metadata(request), s=s)


@router.get("/artifacts/{artifact_id}/provenance")
def chain(
    artifact_id: str,
    request: Request,
    download: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    return use_cases.chain(artifact_id=artifact_id, request=request_metadata(request), download=download, cursor=cursor, limit=limit, s=s)
