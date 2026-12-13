"""Application commands and queries; caller supplies request metadata and transaction."""
from finance_multiagent.application.accounts.access import workspace_scope
from sqlalchemy import select, func, or_, update
from finance_multiagent.infrastructure.persistence.pagination import paginate
from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.persistence.models.notifications import Notification
from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
from finance_multiagent.application.operations import notifications as notice_store
from finance_multiagent.infrastructure.events import cursors as event_cursor
from finance_multiagent.shared.errors import require


def search(q: str, scope: str = "all", workspace_id: str | None = None, limit: int = 20, s=None):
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


def notifications(unread: bool = False, cursor: str | None = None, limit: int = 50, s=None):
    stmt = select(Notification).where(Notification.user_id == current_user(s).id)
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    return paginate(s, stmt, Notification.id, cursor, limit, notice, True)


def unread_count(s=None):
    return {"count": unread_for(s, current_user(s).id)}


def unread_for(s, user_id):
    return s.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user_id, Notification.read_at.is_(None)))


def notification_snapshot(s=None):
    uid = current_user(s).id
    notice_store.lock_user(s, uid)
    _, seq = notice_store.bounds(s, uid)
    return {"snapshot_seq":seq, "event_cursor":event_cursor.encode("notifications", uid, None, uid, seq),
            "unread_count":unread_for(s,uid)}


def mark_read(body: dict, s=None):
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


def submit_job(body: dict):
    require(body.get("kind") in ("etl", "factor", "backtest"), "invalid_argument", "未知作业类型")
    raise DomainError("not_implemented", "P0 仅提供只读预览")


def jobs(workspace_id: str | None = None, s=None):
    if workspace_id:
        owned_workspace(s, current_user(s), workspace_id)
    return {"items": [], "next_cursor": None}


def missing_job(job_id: str):
    raise DomainError("not_found", "P0 没有作业记录")

