from finance_multiagent.application import events as consumers
import json
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.events import outbox
from finance_multiagent.shared.clock import now


class FakeSession:
    def __init__(self):
        self.added = []
        self.info = {}
        self.rows = {}

    def add(self, row):
        self.added.append(row)
        self.rows[row.id] = row

    def flush(self):
        return None

    def commit(self):
        return None

    def begin_nested(self):
        return nullcontext()

    def get(self, model, ident, **_):
        return self.rows.get(ident)

    def execute(self, *_args, **_kwargs):
        return None

    def scalar(self, *_args, **_kwargs):
        return None


def test_enqueue_marks_pending_for_after_commit_delivery():
    session = FakeSession()
    ident = outbox.enqueue(session, "notification.create", {"user_id": uuid4(), "title": "hi", "body": "x"})
    assert session.info["outbox_ids"] == [ident]
    assert session.rows[ident].status == "pending"
    assert session.rows[ident].topic == "notification.create"


def test_failed_delivery_backs_off_then_can_succeed(monkeypatch):
    session = FakeSession()
    ident = outbox.enqueue(session, "notification.create", {"user_id": uuid4(), "title": "hi"})
    row = session.rows[ident]
    monkeypatch.setattr(outbox, "_handle", lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
    assert outbox.deliver(session, row) is False
    assert row.status == "pending" and row.attempts == 1
    assert row.available_at > now()
    monkeypatch.setattr(outbox, "_handle", lambda *_: None)
    row.available_at = now() - timedelta(seconds=1)
    assert outbox.deliver(session, row) is True
    assert row.status == "sent"


def test_approval_resume_is_noop_when_render_succeeded(monkeypatch):
    plan_id = uuid4()
    session = FakeSession()
    payload = {"plan_id": encode_id("pl", plan_id)}
    session.rows[plan_id] = SimpleNamespace(id=plan_id, status="running", waiting_reason=None)
    monkeypatch.setattr(
        session,
        "scalar",
        lambda *_: SimpleNamespace(status="SUCCEEDED"),
    )
    monkeypatch.setattr(session, "get", lambda model, ident, **_: session.rows.get(ident))
    consumers._resume(session, payload)


def test_resume_never_pulls_waiting_plan_back_to_running(monkeypatch):
    plan_id = uuid4()
    session = FakeSession()
    plan = SimpleNamespace(id=plan_id, status="waiting", waiting_reason="needs_attention")
    session.rows[plan_id] = plan
    monkeypatch.setattr(session, "get", lambda model, ident, **_: session.rows.get(ident))
    monkeypatch.setattr(outbox, "now", lambda: (_ for _ in ()).throw(AssertionError("must not mutate")))
    consumers._resume(session, {"plan_id": encode_id("pl", plan_id)})
    assert plan.status == "waiting" and plan.waiting_reason == "needs_attention"


def test_enqueue_payload_with_uuid_is_jsonb_serializable():
    session = FakeSession()
    ident = uuid4()
    workspace_id = uuid4()
    outbox.enqueue(
        session,
        "audit.write",
        {
            "id": ident,
            "workspace_id": workspace_id,
            "actor_id": "us_local",
            "action": "workspace.create",
            "target_id": str(ident),
        },
    )
    encoded = json.dumps(session.added[0].payload)
    restored = json.loads(encoded)
    assert restored["id"] == str(ident)
    assert restored["workspace_id"] == str(workspace_id)
