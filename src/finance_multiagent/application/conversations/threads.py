from finance_multiagent.application.accounts.access import network_admin
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_multiagent.application.conversations.views import thread_body
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.persistence.idempotency import find_receipt
from finance_multiagent.infrastructure.persistence.idempotency import save_receipt
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed
from finance_multiagent.shared.serialization import digest
from finance_multiagent.application.workspaces.service import _limit
from finance_multiagent.application.workspaces.service import _require_match


def _thread(session, user, public_id, *, for_update=False) -> Thread:
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    row = session.get(Thread, parse_id("th", public_id, "线程不存在"),
                      with_for_update=True if for_update else None, populate_existing=for_update)
    if row is None:
        raise DomainError("not_found", "线程不存在")
    workspace = session.get(Workspace, row.workspace_id)
    if workspace is None or (workspace.owner_id != user.id and not network_admin(user)):
        raise DomainError("not_found", "线程不存在")
    return row


def list_threads(session: Session, public_ws, status, cursor, limit):
    user = current_user(session)
    workspace = owned_workspace(session, user, public_ws)
    limit = _limit(limit)
    stmt = select(Thread).where(Thread.workspace_id == workspace.id)
    if status:
        if status not in {"active", "archived"}:
            raise DomainError("invalid_argument", "status 仅支持 active 或 archived")
        stmt = stmt.where(Thread.status == status)
    if cursor:
        parts = decode_cursor(cursor, 2)
        created, ident = typed(parts[0], "dt"), typed(parts[1], "uuid")
        stmt = stmt.where((Thread.created_at < created) | ((Thread.created_at == created) & (Thread.id < ident)))
    rows = session.scalars(stmt.order_by(Thread.created_at.desc(), Thread.id.desc()).limit(limit + 1)).all()
    rows, next_cursor = slice_page(rows, limit, ("created_at", "id"))
    return [thread_body(row) for row in rows], next_cursor


def create_thread(session: Session, payload, request_id, idempotency_key=None):
    user = current_user(session)
    actor_id = encode_id("us", user.id)
    path = "/api/v1/threads"
    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise DomainError("invalid_argument", "幂等键不能为空")
        fingerprint = digest(payload).removeprefix("sha256:")
        previous = find_receipt(session, actor_id, path, idempotency_key, fingerprint)
        if previous is not None:
            return previous.response_json, True
    row = stage_thread(session, payload, request_id)
    body = thread_body(row)
    if idempotency_key is not None:
        save_receipt(session, actor_id, path, idempotency_key, fingerprint, 201, body)
    session.commit()
    return body, False


def stage_thread(session, payload, request_id, *, metadata=None):
    """Create a thread in the caller's transaction."""
    user = current_user(session)
    actor_id = encode_id("us", user.id)
    workspace_id = payload.get("workspace_id")
    if not workspace_id:
        raise DomainError("invalid_argument", "workspace_id 必填")
    workspace = owned_workspace(session, user, workspace_id, for_update=True)
    if workspace.status != "active":
        raise DomainError("forbidden", "已归档工作区不能创建线程")
    stamp = now()
    title = (payload.get("title") or None)
    if title is not None:
        if not isinstance(title, str):
            raise DomainError("invalid_argument", "线程标题须为字符串")
        title = title.strip() or None
    row = Thread(
        id=new_uuid(), workspace_id=workspace.id, title=title, status="active",
        created_by="user:" + actor_id, last_turn_at=None, metadata_json=metadata or {},
        version=1, created_at=stamp, updated_at=stamp,
    )
    session.add(row)
    workspace.last_activity_at = stamp
    workspace.updated_at = stamp
    record(session, workspace_id=workspace.id, actor=user, action="thread.create", target_type="thread",
           target_id=row.id, detail={"title": title}, request_id=request_id)
    return row


def get_thread(session: Session, public_id):
    return thread_body(_thread(session, current_user(session), public_id))


def patch_thread(session: Session, public_id, payload, match, request_id):
    user = current_user(session)
    row = _thread(session, user, public_id, for_update=True)
    _require_match(row, match)
    if "title" in payload:
        title = payload.get("title")
        row.title = None if title is None else str(title).strip()
    if "status" in payload:
        status = payload.get("status")
        if status not in {"active", "archived"}:
            raise DomainError("invalid_argument", "status 仅支持 active 或 archived")
        row.status = status
    row.updated_at = now()
    row.version += 1
    record(session, workspace_id=row.workspace_id, actor=user, action="thread.update", target_type="thread",
           target_id=row.id, detail={"fields": sorted(payload)}, request_id=request_id)
    session.commit()
    session.refresh(row)
    return thread_body(row)
