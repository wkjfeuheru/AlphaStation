from finance_multiagent.application.delivery import requests as use_cases
"""Versioned research outputs, reviewer findings, decisions and format jobs."""
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import db_session, request_metadata
from finance_multiagent.application.delivery.results.quality import Purpose

router = APIRouter(prefix="/api/v1")
DB = Depends(db_session)




from finance_multiagent.application.delivery.requests import Revision


from finance_multiagent.application.delivery.requests import ExportRequest


from finance_multiagent.application.delivery.requests import PurposeRequest


from finance_multiagent.application.delivery.requests import Decision














@router.get("/results")
def listing(workspace_id: str | None = None, purpose: Purpose | None = None, plan_id: str | None = None,
            limit: int = 30, s: Session = DB, cursor: str | None = None):
    return use_cases.listing(workspace_id=workspace_id, purpose=purpose, plan_id=plan_id, limit=limit, s=s, cursor=cursor)


@router.get("/results/{logical_id}/versions")
def versions(logical_id: str, before: int | None = None, limit: int = 30, s: Session = DB):
    return use_cases.versions(logical_id=logical_id, before=before, limit=limit, s=s)


@router.get("/result-versions/{id}")
def read_version(id: str, s: Session = DB):
    return use_cases.read_version(id=id, s=s)


@router.get("/result-versions/{id}/evidence")
def version_evidence(id: str, s: Session = DB):
    return use_cases.version_evidence(id=id, s=s)


@router.get("/result-versions/{id}/reviews")
def reviews(id: str, s: Session = DB):
    return use_cases.reviews(id=id, s=s)






@router.get("/result-versions/{id}/findings")
def findings(id: str, s: Session = DB):
    return use_cases.findings(id=id, s=s)


@router.post("/result-versions/{id}/revisions", status_code=202)
def revise(id: str, body: Revision, request: Request, s: Session = DB, key: str | None = Header(None, alias="Idempotency-Key")):
    return use_cases.revise(id=id, body=body, request=request_metadata(request), s=s, key=key)




@router.get("/result-versions/{id}/exports")
def list_exports(id: str, s: Session = DB):
    return use_cases.list_exports(id=id, s=s)


@router.post("/result-versions/{id}/exports", status_code=202)
def request_export(id: str, body: ExportRequest, s: Session = DB):
    return use_cases.request_export(id=id, body=body, s=s)


@router.post("/exports/{id}/retry", status_code=202)
def retry(id: str, s: Session = DB):
    return use_cases.retry(id=id, s=s)




@router.post("/result-versions/{id}/deliveries", status_code=202)
def add_delivery(id: str, body: PurposeRequest, s: Session = DB):
    return use_cases.add_delivery(id=id, body=body, s=s)




@router.get("/pending-actions")
def actions(status: Literal["pending", "resolved", "cancelled"] = "pending",
            plan_id: str | None = None, result_version_id: str | None = None,
            workspace_id: str | None = None, kind: str | None = None, s: Session = DB):
    return use_cases.actions(status=status, plan_id=plan_id, result_version_id=result_version_id, workspace_id=workspace_id, kind=kind, s=s)




@router.get("/pending-actions/{id}")
def read_action(id: str, s: Session = DB):
    return use_cases.read_action(id=id, s=s)


@router.get("/result-versions/{id}/confirmations")
def confirmations(id: str, s: Session = DB):
    return use_cases.confirmations(id=id, s=s)


@router.post("/pending-actions/{id}/responses")
def respond(id: str, body: Decision, request: Request, s: Session = DB):
    return use_cases.respond(id=id, body=body, request=request_metadata(request), s=s)


