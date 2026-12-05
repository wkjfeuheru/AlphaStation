import re
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from starlette.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy.orm import Session

from finance_multiagent.api.deps import db_session, request_id
from finance_multiagent.api.present import page
from ..core.domain import DomainError
from finance_multiagent.services import files as file_service
from finance_multiagent.services.file_store import MAX_BYTES

router = APIRouter(prefix="/api/v1")


@router.post("/files", status_code=201)
async def upload_file(request: Request, workspace_id: str = Form(), path: str | None = Form(default=None),
                      file: UploadFile = File(), session: Session = Depends(db_session),
                      plan_id: Annotated[str | None,Form()] = None):
    if file.size is not None and file.size > MAX_BYTES:
        raise DomainError("payload_too_large", "单个文件不能超过 200 MB")
    if plan_id is None:
        return await run_in_threadpool(file_service.upload_file,session,workspace_id,path,
                                       file.filename or "upload.bin",file.content_type,file.file,request_id(request))
    def upload():
        from finance_multiagent.api.knowledge import _editable_plan
        from ..core.ids import encode_id
        from finance_multiagent.services.task_graph import require
        plan = _editable_plan(session,plan_id)
        require(encode_id("ws",plan.workspace_id)==workspace_id,
                "permission_denied","附件工作区与研究不匹配")
        return file_service.upload_file(session,workspace_id,path,file.filename or "upload.bin",
                                        file.content_type,file.file,request_id(request),plan=plan)
    return await run_in_threadpool(upload)


@router.get("/files/{file_id}")
def get_file(file_id: str, session: Session = Depends(db_session)):
    return file_service.get_file(session, file_id)


@router.get("/files/{file_id}/preview")
def preview_file(file_id: str, session: Session = Depends(db_session)):
    return file_service.preview_file(session, file_id)


@router.get("/files/{file_id}/content")
def download_file(file_id: str, session: Session = Depends(db_session)):
    row, payload = file_service.file_bytes(session, file_id)
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", row.name) or "download"
    disposition = f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(row.name, safe="")}'
    return Response(payload, media_type=row.mime or "application/octet-stream",
                    headers={"ETag": row.sha256 or "", "Content-Disposition": disposition})


@router.delete("/files/{file_id}", status_code=204)
def remove_file(file_id: str, request: Request, session: Session = Depends(db_session),
                x_confirm_delete: str | None = Header(default=None, alias="X-Confirm-Delete")):
    file_service.remove_file(session, file_id, (x_confirm_delete or "").strip().lower(), request_id(request))
    return Response(status_code=204)


@router.get("/audit-logs")
def audit_logs(actor: str | None = None, start: str | None=Query(None,alias="from"), end: str | None=Query(None,alias="to"), action: str | None = None, target_type: str | None = None, target_id: str | None = None,
               cursor: str | None = None, limit: int = 50, session: Session = Depends(db_session)):
    from .settings import _parse
    items, next_cursor = file_service.list_audit(session, action=action, target_type=target_type,
                                                 target_id=target_id, cursor=cursor, limit=limit, actor=actor, begin=_parse(start) if start else None, end=_parse(end) if end else None)
    return page(items, next_cursor)
