from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed
from finance_multiagent.infrastructure.persistence.models.models import AuditLog
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import network_admin


def record(session: Session, *, workspace_id, actor, action, target_type, target_id, detail, request_id, ip=None):
    from finance_multiagent.infrastructure.events.outbox import enqueue

    enqueue(
        session,
        "audit.write",
        {
            "id": new_uuid(),
            "workspace_id": workspace_id,
            "actor_id": encode_id("us", actor.id),
            "actor_role": actor.role,
            "action": action,
            "target_type": target_type,
            "target_id": str(target_id) if target_id is not None else None,
            "detail": detail,
            "ip": ip,
            "request_id": request_id,
        },
    )


def list_audit(session: Session, *, action, target_type, target_id, cursor, limit, actor, begin, end):
    user = current_user(session)
    if user.role != "admin":
        raise DomainError("forbidden", "需要管理员权限")
    if not 1 <= limit <= 200:
        raise DomainError("invalid_argument", "分页参数无效")
    stmt = select(AuditLog)
    if not network_admin(user):
        stmt = stmt.where(AuditLog.actor_id == encode_id("us", user.id))
    if actor:
        stmt = stmt.where(AuditLog.actor_id == actor)
    if begin:
        stmt = stmt.where(AuditLog.created_at >= begin)
    if end:
        stmt = stmt.where(AuditLog.created_at < end)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if target_type:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id:
        try:
            target = UUID(target_id.split("_")[-1])
        except ValueError:
            raise DomainError("invalid_argument", "目标标识无效") from None
        stmt = stmt.where(AuditLog.target_id == target)
    if cursor:
        stamp, ident = decode_cursor(cursor, 2)
        try:
            created, row_id = typed(stamp, "dt"), typed(ident, "uuid")
        except ValueError:
            raise DomainError("invalid_argument", "分页游标无效") from None
        stmt = stmt.where((AuditLog.created_at < created) | ((AuditLog.created_at == created) & (AuditLog.id < row_id)))
    rows = session.scalars(stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)).all()
    return slice_page(rows, limit, ("created_at", "id"))
