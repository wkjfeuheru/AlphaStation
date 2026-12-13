"""Application wiring for durable Harness and business event consumers."""
import json
from uuid import UUID
from finance_multiagent.shared.ids import decode_id, new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.events import EventRouter


def root_event(session, row):
    payload = row.payload or {}
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    from finance_multiagent.infrastructure.persistence.models.models import TurnEvent
    from finance_multiagent.infrastructure.persistence.roots import consume
    item = session.get(PlanEvent, UUID(payload['event_id']))
    if item is None:
        raise ValueError('missing durable root event')
    if item.thread_id and item.thread_seq:
        from sqlalchemy import select
        mirror = session.scalar(select(TurnEvent).where(TurnEvent.thread_id == item.thread_id,
                                                        TurnEvent.thread_seq == item.thread_seq))
        if mirror:
            from finance_multiagent.infrastructure.cache.redis import redis_client
            with redis_client() as client:
                client.publish(f'thread:{item.thread_id}', json.dumps(
                    {'event': item.type, 'persistent': True, 'seq': mirror.thread_seq, **mirror.payload}, default=str))
    if consume(session, 'root.scheduler', item.id):
        if item.type.startswith(('task.', 'supplement.')):
            from finance_multiagent.application.research import orchestration as planning_runtime
            from finance_multiagent.application.research import root_state as root_execution
            planning_runtime.advance(session, root_execution.locked(session, item.plan_id), event=item)
    if item.type in {"delivery.completed", "delivery.action_required", "export.completed", "export.failed", "plan.failed"}:
        from finance_multiagent.application.operations.notifications import publish_research_event
        if consume(session, "root.notification", item.id):
            publish_research_event(session, item)


def deliver(session, row):
    router = EventRouter({
        "root.event": root_event,
        "notification.create": lambda session, event: _notify(session, event.id, event.payload or {}),
        "audit.write": lambda session, event: _audit(session, event.payload or {}),
        "approval.resume": lambda session, event: _resume(session, event.payload or {}),
        "approval.decided": lambda session, event: _resume(session, event.payload or {}),
        "memory.deleted": erase_memory,
        "harness.approval_decided": resume_tool_approval,
    })
    return router.deliver(session, row)


def erase_memory(session, event):
    from finance_multiagent.infrastructure.storage.vectors import Vectors
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryTombstone
    payload = event.payload
    tombstone = session.get(MemoryTombstone, UUID(payload["logical_id"]))
    if not tombstone or str(tombstone.workspace_id) != payload["workspace_id"]:
        raise PermissionError("memory deletion scope mismatch")
    Vectors(payload["collection"]).delete_logical(payload["workspace_id"], payload["logical_id"])


def resume_tool_approval(session, event):
    from finance_multiagent.application.operations.tool_approvals import resume
    return resume(session, event)

def _notify(session, outbox_id, payload):
    from finance_multiagent.application.operations.notifications import publish
    publish(session, outbox_id, payload)


def _audit(session, payload):
    from finance_multiagent.infrastructure.persistence.models.models import AuditLog

    target = payload.get("target_id")
    session.add(
        AuditLog(
            id=_uuid(payload.get("id")) or new_uuid(),
            workspace_id=_uuid(payload.get("workspace_id")) if payload.get("workspace_id") else None,
            actor_id=payload["actor_id"],
            actor_role=payload.get("actor_role"),
            action=payload["action"],
            target_type=payload.get("target_type"),
            target_id=None if not target else (target if not isinstance(target, str) else _uuid(target)),
            detail=payload.get("detail"),
            ip=payload.get("ip"),
            request_id=payload.get("request_id"),
            created_at=now(),
        )
    )


def _uuid(value):
    from uuid import UUID

    try:
        return UUID(str(value))
    except ValueError:
        try:
            return decode_id(str(value).split("_")[0], value)
        except Exception:
            return None


def _resume(session, payload):
    from finance_multiagent.infrastructure.persistence.models.models import Plan

    public = payload.get("plan_id")
    if not public:
        return
    plan = session.get(Plan, decode_id("pl", public), with_for_update=True)
    if plan is None or plan.status != "running":
        return

