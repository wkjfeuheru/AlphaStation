from finance_multiagent.services.access import workspace_scope
import asyncio
from ..services.auth import session_stream
import json
import time
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func, or_, update

from .planning import DB, paginate
from .present import iso
from ..db.models import Workspace, Plan, Thread, File
from ..db.session import session_factory
from ..core.domain import DomainError
from ..core.ids import encode_id
from ..services.access import current_user, owned_workspace, parse_id
from ..core.clock import now
from ..services.notifications import Notification
from ..db.delivery import ResultVersion
from ..services import notifications as notice_store
from ..events import cursor as event_cursor
from ..services.task_graph import require

router = APIRouter(prefix="/api/v1")


@router.get("/search")
def search(q: str, scope: str = "all", workspace_id: str | None = None, limit: int = 20, s=DB):
    term = q.strip()
    scopes = set(scope.split(","))
    tables = {
        "workspace": (Workspace, Workspace.name, "ws"),
        "threads": (Thread, Thread.title, "th"),
        "plans": (Plan, Plan.title, "pl"),
        "files": (File, File.name, "file"),
        "results": (ResultVersion, Plan.title, "rv"),
    }
    require(
        2 <= len(term) <= 256 and 1 <= limit <= 100 and (scopes == {"all"} or scopes <= tables.keys()),
        "invalid_argument",
        "请输入至少两个字符并选择有效的范围",
    )
    user = current_user(s)
    ws = owned_workspace(s, user, workspace_id).id if workspace_id else None
    matches = []
    for kind, (table, title, prefix) in tables.items():
        if "all" not in scopes and kind not in scopes:
            continue
        wid = Workspace.id if table is Workspace else table.workspace_id
        score = func.similarity(title, term)
        stmt = select(table.id, title, wid, score).select_from(table)
        if table is ResultVersion:
            stmt=stmt.join(Plan,Plan.id==ResultVersion.plan_id)
        if table is not Workspace:
            stmt = stmt.join(Workspace, Workspace.id == wid)
        stmt = stmt.where(
            workspace_scope(user), or_(title.icontains(term, autoescape=True), title.op("%")(term))
        )
        if ws:
            stmt = stmt.where(wid == ws)
        if table is File:
            stmt = stmt.where(File.removed_at.is_(None))
        for ident, label, workspace, rank in s.execute(stmt.order_by(score.desc(), table.id).limit(limit)):
            public = encode_id(prefix, ident)
            root = "#/workspace/" + encode_id("ws", workspace)
            href = {
                "workspace": root,
                "threads": root + "?thread=" + public,
                "plans": "#/plans/" + public,
                "files": root + "?file=" + public,
                "results": "#/drafts/" + public,
            }[kind]
            matches.append(
                (rank, {"scope": kind, "id": public, "title": label, "snippet": label, "href": href})
            )
    matches.sort(key=lambda row: (-row[0], row[1]["id"]))
    return {"items": [v for _, v in matches[:limit]]}


def notice(n):
    return {
        "id": encode_id("ntf", n.id),
        "seq": n.user_seq,
        "tone": n.tone,
        "title": n.title,
        "icon": n.icon,
        "body": n.body,
        "href": n.href,
        "read_at": iso(n.read_at),
        "created_at": iso(n.created_at),
        "category": n.category,
    }


@router.get("/notifications")
def notifications(unread: bool = False, cursor: str | None = None, limit: int = 50, s=DB):
    stmt = select(Notification).where(Notification.user_id == current_user(s).id)
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    return paginate(s, stmt, Notification.id, cursor, limit, notice, True)


@router.get("/notifications/unread-count")
def unread_count(s=DB):
    return {"count": unread_for(s, current_user(s).id)}


def unread_for(s, user_id):
    return s.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user_id, Notification.read_at.is_(None)))


@router.get("/notifications/snapshot")
def notification_snapshot(s=DB):
    uid = current_user(s).id
    notice_store.lock_user(s, uid)
    _, seq = notice_store.bounds(s, uid)
    return {"snapshot_seq":seq, "event_cursor":event_cursor.encode("notifications", uid, None, uid, seq),
            "unread_count":unread_for(s,uid)}


@router.post("/notifications/read")
def mark_read(body: dict, s=DB):
    ids = body.get("ids")
    require(
        body == {"all": True} or set(body) == {"ids"} and isinstance(ids, list) and 0 < len(ids) <= 500,
        "invalid_argument",
        "请指定通知编号或全部已读",
    )
    uid = current_user(s).id
    notice_store.lock_user(s, uid)
    stmt = update(Notification).where(
        Notification.user_id == uid, Notification.read_at.is_(None)
    )
    if ids:
        stmt = stmt.where(Notification.id.in_([parse_id("ntf", k) for k in ids]))
    count = s.execute(stmt.values(read_at=now())).rowcount
    if count:
        notice_store.append(s, uid, "notification.updated", detail={"updated":count})
    s.commit()
    return {"updated": count}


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
    require(body.get("kind") in ("etl", "factor", "backtest"), "invalid_argument", "未知作业类型")
    raise DomainError("not_implemented", "P0 仅提供只读预览")


@router.get("/jobs")
def jobs(workspace_id: str | None = None, s=DB):
    if workspace_id:
        owned_workspace(s, current_user(s), workspace_id)
    return {"items": [], "next_cursor": None}


@router.get("/jobs/{job_id}")
@router.get("/jobs/{job_id}/logs")
@router.post("/jobs/{job_id}/cancel")
def missing_job(job_id: str):
    raise DomainError("not_found", "P0 没有作业记录")
