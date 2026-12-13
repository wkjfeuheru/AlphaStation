from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy.dialects import postgresql

from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.infrastructure.persistence.workspace_paging import pinned_activity_keyset
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed


STAMP = datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc)
FIRST = UUID("01900000-0000-7000-8000-000000000001")
SECOND = UUID("01900000-0000-7000-8000-000000000002")
THIRD = UUID("01900000-0000-7000-8000-000000000003")


def test_slice_page_cursor_is_last_returned_row_not_the_extra():
    rows = [
        SimpleNamespace(pinned=True, last_activity_at=STAMP, id=FIRST),
        SimpleNamespace(pinned=False, last_activity_at=STAMP, id=SECOND),
        SimpleNamespace(pinned=False, last_activity_at=STAMP, id=THIRD),
    ]
    page, cursor = slice_page(rows, 2, ("pinned", "last_activity_at", "id"))
    assert [row.id for row in page] == [FIRST, SECOND]
    pin, activity, ident = [typed(part, kind) for part, kind in zip(decode_cursor(cursor, 3), ("bool", "dt", "uuid"))]
    assert pin is False and activity == STAMP and ident == SECOND


def test_pinned_activity_keyset_compiles_with_python_bool():
    sql = str(pinned_activity_keyset(True, STAMP, FIRST).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "CAST(workspaces.pinned AS INTEGER)" in sql
    assert "CAST(workspaces.pinned AS INTEGER) < 1" in sql
