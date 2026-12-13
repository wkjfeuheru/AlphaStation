from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from finance_multiagent.application.api.deps import db_session
from finance_multiagent.application.api.deps import request_id
from finance_multiagent.shared.paging import page
from finance_multiagent.application.workspaces import files as file_service
from finance_multiagent.application.conversations import threads as thread_service
from finance_multiagent.application.workspaces import service as workspace_service

router = APIRouter(prefix="/api/v1")


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    goal: str | None = Field(default=None, max_length=8000)
    root_path: str | None = Field(default=None, max_length=4096)


class WorkspacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default=None, min_length=1, max_length=80)
    goal: str | None = Field(default=None, max_length=8000)
    pinned: StrictBool = None
    turn_warn_cny: Decimal = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=6)
    turn_limit_cny: Decimal = Field(default=None, gt=0, allow_inf_nan=False, max_digits=18, decimal_places=6)


class WorkspaceRoot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root_path: str | None = Field(max_length=4096)


@router.get("/workspaces")
def list_workspaces(status: str | None = None, q: str | None = None, pinned: bool | None = None,
                    cursor: str | None = None, limit: int = 50, session: Session = Depends(db_session)):
    items, next_cursor = workspace_service.list_workspaces(
        session, status=status, q=q, pinned=pinned, cursor=cursor, limit=limit)
    return page(items, next_cursor)


@router.post("/workspaces", status_code=201)
def create_workspace(payload: WorkspaceCreate, request: Request, session: Session = Depends(db_session)):
    body = workspace_service.create_workspace(session, payload.model_dump(), request_id(request))
    return JSONResponse(body, status_code=201, headers={"Location": f"/api/v1/workspaces/{body['id']}"})


@router.get("/workspaces/{ws_id}")
def get_workspace(ws_id: str, session: Session = Depends(db_session)):
    return workspace_service.get_workspace(session, ws_id)


@router.patch("/workspaces/{ws_id}")
def patch_workspace(ws_id: str, payload: WorkspacePatch, request: Request, session: Session = Depends(db_session),
                    if_match: str | None = Header(default=None, alias="If-Match")):
    return workspace_service.patch_workspace(session, ws_id, payload.model_dump(exclude_unset=True), if_match, request_id(request))


@router.post("/workspaces/{ws_id}/archive")
def archive_workspace(ws_id: str, request: Request, session: Session = Depends(db_session)):
    return workspace_service.archive_workspace(session, ws_id, request_id(request))


@router.post("/workspaces/{ws_id}/restore")
def restore_workspace(ws_id: str, request: Request, session: Session = Depends(db_session)):
    return workspace_service.restore_workspace(session, ws_id, request_id(request))


@router.delete("/workspaces/{ws_id}", status_code=202)
def delete_workspace(ws_id: str, request: Request, session: Session = Depends(db_session)):
    workspace_service.delete_workspace(session, ws_id, request_id(request))
    return {"workspace_id": ws_id, "storage_cleanup": "queued"}


@router.put("/workspaces/{ws_id}/root")
def bind_root(ws_id: str, payload: WorkspaceRoot, request: Request, session: Session = Depends(db_session)):
    return workspace_service.bind_root(session, ws_id, payload.root_path, request_id(request))


@router.get("/workspaces/{ws_id}/threads")
def list_threads(ws_id: str, status: str | None = None, cursor: str | None = None, limit: int = 50,
                 session: Session = Depends(db_session)):
    items, next_cursor = thread_service.list_threads(session, ws_id, status, cursor, limit)
    return page(items, next_cursor)


@router.get("/workspaces/{ws_id}/files")
def list_files(ws_id: str, path: str | None = None, cursor: str | None = None, limit: int = 50,
               session: Session = Depends(db_session)):
    items, next_cursor = file_service.list_files(session, ws_id, path, cursor, limit)
    return page(items, next_cursor)
