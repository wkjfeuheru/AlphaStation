from finance_multiagent.application.operations import inbox as use_cases
import asyncio
from finance_multiagent.application.api.security import session_stream
import json
import time
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from finance_multiagent.application.api.deps import DB
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.operations import notifications as notice_store
from finance_multiagent.infrastructure.events import cursors as event_cursor

router = APIRouter(prefix="/api/v1")


@router.get("/search")
def search(q: str, scope: str = "all", workspace_id: str | None = None, limit: int = 20, s=DB):
    return use_cases.search(q=q, scope=scope, workspace_id=workspace_id, limit=limit, s=s)




@router.get("/notifications")
def notifications(unread: bool = False, cursor: str | None = None, limit: int = 50, s=DB):
    return use_cases.notifications(unread=unread, cursor=cursor, limit=limit, s=s)


@router.get("/notifications/unread-count")
def unread_count(s=DB):
    return use_cases.unread_count(s=s)




@router.get("/notifications/snapshot")
def notification_snapshot(s=DB):
    return use_cases.notification_snapshot(s=s)


@router.post("/notifications/read")
def mark_read(body: dict, s=DB):
    return use_cases.mark_read(body=body, s=s)


@router.get("/notifications/events")
def notification_events(request: Request, cursor: str | None = None, s=DB):
    uid = current_user(s).id
    earliest, latest = notice_store.bounds(s, uid)
    start = event_cursor.position(request.headers.get("last-event-id") or cursor,
                                 "notifications", uid, None, uid, earliest=earliest, latest=latest)
    s.close()

    def read(cursor):
        with session_factory()() as db:
            Event = notice_store.NotificationEvent
            return list(db.scalars(select(Event).where(Event.user_id == uid, Event.seq > cursor)
                                   .order_by(Event.seq).limit(128)))

    async def stream():
        cursor = start
        heartbeat = time.monotonic()
        yield ": connected\n\n"
        while not await request.is_disconnected():
            rows = await asyncio.to_thread(read, cursor)
            for event in rows:
                cursor = event.seq
                signed = event_cursor.encode("notifications", uid, None, uid, cursor)
                data = {**event.payload, "seq":cursor, "event_id":str(event.id),
                        "notification_id":encode_id("ntf",event.notification_id) if event.notification_id else None}
                yield f"id: {signed}\nevent: {event.type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            if time.monotonic() - heartbeat >= 15:
                yield ": heartbeat\n\n"
                heartbeat = time.monotonic()
            if len(rows) < 128:
                await asyncio.sleep(0.2)

    return StreamingResponse(
        session_stream(request, stream()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/jobs")
def submit_job(body: dict):
    return use_cases.submit_job(body=body)


@router.get("/jobs")
def jobs(workspace_id: str | None = None, s=DB):
    return use_cases.jobs(workspace_id=workspace_id, s=s)


@router.get("/jobs/{job_id}")
@router.get("/jobs/{job_id}/logs")
@router.post("/jobs/{job_id}/cancel")
def missing_job(job_id: str):
    return use_cases.missing_job(job_id=job_id)
