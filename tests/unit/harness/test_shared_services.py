from hashlib import sha256
from types import SimpleNamespace

import pytest


def test_artifact_store_checks_scope_integrity_and_bound_before_read():
    from finance_multiagent.harness.runtime.artifacts import ArtifactService
    reads = []
    backend = SimpleNamespace(read=lambda key, limit: reads.append(key) or b"report")
    service = ArtifactService(backend, authorize=lambda scope, ref: scope == "owner")
    ref = {"key": "file", "sha256": sha256(b"report").hexdigest(), "size": 6}
    with pytest.raises(PermissionError):
        service.read("other", ref)
    assert reads == []
    assert service.read("owner", ref) == b"report"
    with pytest.raises(ValueError, match="integrity"):
        service.read("owner", {**ref, "sha256": "0" * 64})


def test_sandbox_manager_owns_one_backend_and_confirms_stop_before_release():
    from finance_multiagent.harness.runtime.sandbox import SandboxManager
    calls = []
    def request(method, resource, **kwargs):
        calls.append((method, resource))
        return {"status": "running"} if resource.endswith("/stop") else None
    manager = SandboxManager(SimpleNamespace(request=request, images=lambda: {"bash": "sha256:one"}, close=lambda: None))
    with pytest.raises(RuntimeError, match="stop"):
        manager.cleanup("execution")
    assert calls == [("POST", "executions/execution/stop")]
