import base64
from datetime import datetime
from uuid import UUID

from sqlalchemy import Integer, cast


def encode_cursor(values):
    parts = []
    for value in values:
        if isinstance(value, datetime):
            parts.append(value.isoformat())
        elif isinstance(value, UUID):
            parts.append(value.hex)
        elif isinstance(value, bool):
            parts.append("1" if value else "0")
        else:
            parts.append("" if value is None else str(value))
    raw = "\x1f".join(parts).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor, size):
    pad = "=" * (-len(cursor) % 4)
    try:
        parts = base64.urlsafe_b64decode(cursor + pad).decode().split("\x1f")
    except (ValueError, UnicodeDecodeError) as error:
        from .domain import DomainError
        raise DomainError("invalid_argument", "分页游标无效") from error
    if len(parts) != size:
        from .domain import DomainError
        raise DomainError("invalid_argument", "分页游标无效")
    return parts


def typed(part, kind):
    if kind == "dt":
        return datetime.fromisoformat(part)
    if kind == "uuid":
        return UUID(hex=part)
    if kind == "bool":
        return part == "1"
    return part


def slice_page(rows, limit, fields):
    rows = list(rows)
    if len(rows) <= limit:
        return rows, None
    page = rows[:limit]
    last = page[-1]
    return page, encode_cursor(tuple(getattr(last, field) for field in fields))


def pinned_activity_keyset(pin, activity, ident):
    from finance_multiagent.db.models import Workspace
    pin_i = 1 if pin else 0
    pinned_i = cast(Workspace.pinned, Integer)
    return (
        (pinned_i < pin_i)
        | ((pinned_i == pin_i) & (Workspace.last_activity_at < activity))
        | ((pinned_i == pin_i) & (Workspace.last_activity_at == activity) & (Workspace.id < ident))
    )
