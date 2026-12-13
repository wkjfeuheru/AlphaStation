"""Single-column keyset pagination shared by API collections."""
from finance_multiagent.shared.paging import page
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import encode_cursor


def _limit(value):
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 200:
        raise DomainError("invalid_argument", "分页大小须为 1–200 的整数")
    return value


def paginate(s, query, key, cursor, limit, view=None, descending=False, *, batch_view=None):
    limit = _limit(limit)
    if cursor:
        val = decode_cursor(cursor, 1)[0]
        if key.key == "id":
            from uuid import UUID

            try:
                val = UUID(val)
            except ValueError as exc:
                raise DomainError("invalid_argument", "无效分页游标") from exc
        elif key.key == "version":
            try:
                val = int(val)
            except ValueError as exc:
                raise DomainError("invalid_argument", "无效版本游标") from exc
        query = query.where(key < val if descending else key > val)
    rows = list(s.scalars(query.order_by(key.desc() if descending else key).limit(limit + 1)))
    return page(
        batch_view(s, rows[:limit]) if batch_view else [view(x) for x in rows[:limit]],
        encode_cursor([getattr(rows[limit - 1], key.key)]) if len(rows) > limit else None,
    )
