from sqlalchemy.orm import Session

from ..core.ids import encode_id, new_uuid
from ..core.clock import now


def record(session: Session, *, workspace_id, actor, action, target_type, target_id, detail, request_id, ip=None):
    from finance_multiagent.services.outbox import enqueue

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
