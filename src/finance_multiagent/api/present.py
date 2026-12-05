from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from ..core.ids import encode_id

SHANGHAI = ZoneInfo("Asia/Shanghai")


def parse_timestamp(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if len(text) == 10:
        text += "T00:00:00+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso(value: datetime | None):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SHANGHAI).isoformat(timespec="seconds")


def money(value):
    return format(Decimal(value), ".6f")


def owner_ref(user):
    return {"id": encode_id("us", user.id), "display_name": user.display_name}


def workspace_body(row, owner, counts, can_change_root):
    bound = bool(row.root_path)
    return {
        "id": encode_id("ws", row.id), "name": row.name, "goal": row.goal,
        "tickers": list(row.tickers or []),
        "turn_warn_cny": money(row.turn_warn_cny), "turn_limit_cny": money(row.turn_limit_cny),
        "root_path": row.root_path, "root_status": "bound" if bound else "unbound",
        "can_change_root": can_change_root, "owner": owner_ref(owner), "status": row.status,
        "pinned": row.pinned, "counts": counts, "last_activity_at": iso(row.last_activity_at),
        "archived_at": iso(row.archived_at), "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at), "version": row.version,
    }


def thread_body(row):
    return {
        "id": encode_id("th", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "title": row.title, "status": row.status, "created_by": row.created_by,
        "last_turn_at": iso(row.last_turn_at), "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at), "version": row.version,
    }


def file_body(row):
    return {
        "id": encode_id("file", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "path": row.path, "name": row.name, "mime": row.mime, "size_bytes": row.size_bytes,
        "sha256": row.sha256, "removed_at": iso(row.removed_at), "origin": row.origin,
        "readonly": row.readonly, "created_at": iso(row.created_at),
    }


def page(items, next_cursor=None):
    return {"items": items, "next_cursor": next_cursor}
