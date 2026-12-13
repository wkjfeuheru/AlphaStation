from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from finance_multiagent.application.conversations import service as conversation
from finance_multiagent.shared.paging import encode_cursor


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, groups):
        self.groups = list(groups)
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return _Rows(self.groups.pop(0))


def _turn(turn_id, thread_id, created, content, status="running"):
    return SimpleNamespace(
        id=turn_id, thread_id=thread_id, status=status, input_json={"content": content},
        answer_json={"content": content + " answer"}, error=None,
        created_at=created, ended_at=created,
    )


def test_list_messages_uses_bounded_role_queries(monkeypatch):
    thread = SimpleNamespace(id=uuid4())
    t1 = _turn(uuid4(), thread.id, datetime(2026, 11, 20, 2, 0, tzinfo=timezone.utc), "one", "succeeded")
    t2 = _turn(uuid4(), thread.id, datetime(2026, 11, 20, 2, 2, tzinfo=timezone.utc), "two")
    event = SimpleNamespace(id=uuid4(), payload={"tool_call_id": "call-1", "result_summary": "ok"})
    session = _Session([
        [(t1, datetime(2026, 11, 20, 2, 0, tzinfo=timezone.utc), "tu_" + t1.id.hex),
         (t2, datetime(2026, 11, 20, 2, 2, tzinfo=timezone.utc), "tu_" + t2.id.hex)],
        [(t1, datetime(2026, 11, 20, 2, 1, tzinfo=timezone.utc), "tu_" + t1.id.hex + ":assistant")],
        [(event, t2, datetime(2026, 11, 20, 2, 3, tzinfo=timezone.utc),
          "tu_" + t2.id.hex + ":tool:call-1")],
    ])
    monkeypatch.setattr(conversation, "_thread", lambda *_: thread)
    monkeypatch.setattr(conversation, "current_user", lambda *_: SimpleNamespace(id=uuid4()))

    page, next_cursor = conversation.list_messages(session, "th_x", None, 2)

    assert [item["role"] for item in page] == ["tool", "user"]
    assert page[0]["id"] == "tu_" + t2.id.hex + ":tool:call-1"
    assert page[1]["content"] == "two"
    assert next_cursor == encode_cursor(("2026-11-20T10:02:00+08:00", "tu_" + t2.id.hex))
    assert len(session.statements) == 3
    sql = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert "date_trunc" in sql and "LIMIT" in sql and "COLLATE" in sql


def test_list_messages_pushes_cursor_into_each_role(monkeypatch):
    thread = SimpleNamespace(id=uuid4())
    session = _Session([[], [], []])
    monkeypatch.setattr(conversation, "_thread", lambda *_: thread)
    monkeypatch.setattr(conversation, "current_user", lambda *_: SimpleNamespace(id=uuid4()))
    cursor = encode_cursor(("2026-11-20T10:02:00+08:00", "tu_demo"))
    page, next_cursor = conversation.list_messages(session, "th_x", cursor, 5)
    assert page == [] and next_cursor is None
    for statement in session.statements:
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "date_trunc" in sql and "COLLATE" in sql and "LIMIT" in sql