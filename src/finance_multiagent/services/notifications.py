from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import BigInteger, DateTime
from datetime import datetime
from uuid import UUID, uuid5
from ..db.models import Base, Workspace
from ..core.ids import decode_id, encode_id, new_uuid
from ..core.clock import now


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    user_seq: Mapped[int] = mapped_column(BigInteger)
    tone: Mapped[str]
    title: Mapped[str]
    body: Mapped[str | None]
    icon: Mapped[str | None]
    href: Mapped[str | None]
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str | None]
    source_event_id: Mapped[UUID | None]


class NotificationEvent(Base):
    __tablename__ = "notification_events"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    seq: Mapped[int] = mapped_column(BigInteger)
    notification_id: Mapped[UUID | None]
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int]
    enabled: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


CATEGORIES = {"delivery": True, "actions": True, "failures": True, "exports": True}


def lock_user(session, user_id):
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:user, 6201))"), {"user": str(user_id)})


def bounds(session, user_id):
    low, high = session.execute(select(func.min(NotificationEvent.seq), func.max(NotificationEvent.seq))
                                .where(NotificationEvent.user_id == user_id)).one()
    return low, high or 0


def append(session, user_id, event_type, *, notification_id=None, detail=None):
    _, seq = bounds(session, user_id)
    session.add(NotificationEvent(id=new_uuid(), user_id=user_id, seq=seq + 1,
        notification_id=notification_id, type=event_type, payload=detail or {}, created_at=now()))
    session.flush()


def preferences(session, user_id):
    row = session.get(NotificationPreference, user_id, populate_existing=True)
    return {"version":row.version if row else 0, "enabled":{**CATEGORIES, **(row.enabled if row else {})}}


def set_preferences(session, user_id, expected, enabled):
    from .task_graph import require
    lock_user(session, user_id)
    current = preferences(session, user_id)
    require(current["version"] == expected, "stale_version", "通知偏好已变化，请重新加载")
    require(enabled and set(enabled) <= CATEGORIES.keys(), "invalid_argument", "通知类型无效")
    row = session.get(NotificationPreference, user_id)
    merged = {**current["enabled"], **enabled}
    if row is None:
        row = NotificationPreference(user_id=user_id, enabled=merged, version=1, updated_at=now())
        session.add(row)
    else:
        row.enabled, row.version, row.updated_at = merged, row.version + 1, now()
    session.flush()
    return {"version": row.version, "enabled": row.enabled}


def publish(session, identity, payload):
    uid = UUID(str(payload["user_id"]))
    lock_user(session, uid)
    category = payload.get("category")
    if session.get(Notification, identity) is not None or (category and not preferences(session, uid)["enabled"].get(category)):
        return
    seq = session.scalar(select(func.max(Notification.user_seq)).where(Notification.user_id == uid)) or 0
    event = payload.get("source_event_id")
    session.add(Notification(id=identity, user_id=uid, user_seq=seq+1, category=category,
        source_event_id=UUID(str(event)) if event else None, tone=payload.get("tone") or "info",
        title=payload["title"], body=payload.get("body"), href=payload.get("href"), created_at=now()))
    session.flush()
    append(session, uid, "notification.created", notification_id=identity)


def research_notice(plan, kind, fields):
    path = "#/plans/" + encode_id("pl", plan.id)
    result = fields.get("result_version_id")
    if kind == "delivery.completed" and result:
        return {"key": "delivered:" + str(fields["delivery_record_id"]), "category":"delivery", "tone":"ok",
                "title":"研究已交付", "href":"#/drafts/" + result}
    if kind == "delivery.action_required" and fields.get("action_id"):
        action = fields["action_id"]
        return {"key":"pending:" + action, "category":"actions", "tone":"info", "title":"研究有待办需要你处理",
                "href":"#/approvals/" + action}
    if kind in {"export.completed", "export.failed"} and (fields.get("required") or fields.get("requested")) and fields.get("export_id"):
        status = "文件已生成" if kind == "export.completed" else "文件生成失败"
        return {"key":f'{fields["export_id"]}:{fields.get("attempt",1)}:{kind}', "category":"exports",
                "tone":"ok" if kind == "export.completed" else "warn", "title":f'{fields["format"].upper()} {status}',
                "href":"#/drafts/" + result + "?export=" + fields["export_id"] if result else path}
    if kind == "plan.failed":
        return {"key":"failed:" + str(plan.id), "category":"failures", "tone":"warn",
                "title":"研究执行失败", "href":path}
    return None


def publish_research_event(session, event):
    from ..db.models import Plan
    payload = event.payload
    plan = session.get(Plan, event.plan_id)
    if not plan:
        return
    notice = research_notice(plan, event.type, payload)
    if notice is None:
        return
    initiator = (plan.root_spec or {}).get("initiator_id")
    uid = UUID(initiator) if initiator else session.scalar(select(Workspace.owner_id).where(Workspace.id == plan.workspace_id))
    if uid:
        publish(session, uuid5(uid, notice["key"]), {**notice, "user_id":uid,
                "body":plan.title, "source_event_id":event.id})


def notify(s, uid, tone, title, body, href):
    from finance_multiagent.services.outbox import enqueue

    enqueue(
        s,
        "notification.create",
        {"user_id": uid, "tone": tone, "title": title, "body": body, "href": href},
    )


def plan_notice(s, plan, kind, fields):
    labels = {
        "approval.requested": ("info", "点评待审批"),
        "approval.reassigned": ("info", "点评待审批"),
        "approval.decided": ("info", "审批已有结果"),
        "plan.succeeded": ("ok", "研究计划已完成"),
        "plan.failed": ("warn", "研究计划执行失败"),
        "plan.cancelled": ("info", "研究计划已取消"),
    }
    if kind not in labels:
        return
    uid = s.scalar(select(Workspace.owner_id).where(Workspace.id == plan.workspace_id))
    href = "#/plans/" + encode_id("pl", plan.id)
    if kind.startswith("approval.") and fields.get("approval_id"):
        href = "#/approvals/" + fields["approval_id"]
    recipients = {uid}
    if kind in {"approval.requested", "approval.reassigned"} and fields.get("assignee_id"):
        recipients.add(decode_id("us", fields["assignee_id"]))
    for recipient in sorted(recipients):
        notify(s, recipient, *labels[kind], plan.title, href)
