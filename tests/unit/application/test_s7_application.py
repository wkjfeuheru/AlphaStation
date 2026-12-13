from types import SimpleNamespace
from uuid import uuid4

import pytest


def test_research_notices_distinguish_delivery_and_format_attempt():
    from finance_multiagent.application.operations.notifications import research_notice

    plan = SimpleNamespace(id=uuid4(), title="隔离研究")
    export = {"export_id": "ex_" + uuid4().hex, "format": "pdf", "attempt": 1, "required": True}
    assert research_notice(plan, "plan.succeeded", {}) is None
    assert research_notice(plan, "task.succeeded", {}) is None
    assert research_notice(plan, "export.completed", {**export, "required": False}) is None
    assert research_notice(plan, "export.completed", {**export, "required": False,"requested":True})["category"]=="exports"
    failed = research_notice(plan, "export.failed", export)
    finished = research_notice(plan, "export.completed", {**export, "attempt": 2})
    assert failed["key"] != finished["key"]
    assert failed["href"] == finished["href"]
    assert finished["category"] == "exports"
    assert "交付完成" not in finished["title"]


def test_signed_channel_watermark_rejects_wrong_subject_or_expired_position(monkeypatch):
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.infrastructure.events import cursors as cursor

    monkeypatch.setenv("FMA_EVENT_CURSOR_KEY", "s7-test")
    user, other, thread, workspace = (uuid4() for _ in range(4))
    token = cursor.encode("thread", thread, workspace, user, 3)
    assert cursor.position(token, "thread", thread, workspace, user, earliest=4, latest=8) == 3
    with pytest.raises(DomainError) as exc:
        cursor.position(token, "thread", thread, workspace, user, earliest=5, latest=8)
    assert exc.value.code == "cursor_expired"
    with pytest.raises(DomainError) as exc:
        cursor.position(token, "thread", thread, workspace, other, earliest=1, latest=8)
    assert exc.value.code == "cursor_invalid"


def test_browser_application_contract_routes_are_registered():
    from finance_multiagent.composition.web import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/v1/threads/{thread_id}/research"]
    assert "get" in paths["/api/v1/notifications/snapshot"]
    assert "patch" in paths["/api/v1/settings/notifications"]
