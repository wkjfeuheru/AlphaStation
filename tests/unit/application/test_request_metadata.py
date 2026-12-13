from types import SimpleNamespace


def test_export_audit_accepts_request_identity_without_http_request(monkeypatch):
    from finance_multiagent.application.delivery import artifact_views
    captured = []
    monkeypatch.setattr(artifact_views, "current_user", lambda _: "actor")
    monkeypatch.setattr(artifact_views, "record", lambda *a, **kw: captured.append(kw))
    row = SimpleNamespace(id="artifact", workspace_id="workspace", kind="file", sha256="hash", version=1)
    artifact_views.audit_export(object(), row, "request-123")
    assert captured[0]["request_id"] == "request-123"
    assert captured[0]["target_id"] == "artifact"
