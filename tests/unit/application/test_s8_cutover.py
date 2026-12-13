from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_admission_distinguishes_existing_requests_and_sealed_state():
    from finance_multiagent.application.operations.release import admits

    closed = datetime.now(timezone.utc)
    assert admits("open", closed)
    assert not admits("draining", closed)
    assert admits("draining", closed, accepted_at=closed-timedelta(seconds=1))
    assert not admits("draining", closed, accepted_at=closed+timedelta(seconds=1))
    assert not admits("sealed", closed, accepted_at=closed-timedelta(seconds=1))


def test_cutover_requires_version_and_no_unresolved_operations():
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.operations.release import verify_transition

    state = SimpleNamespace(mode="draining", version=2)
    assert verify_transition(state, "sealed", 2, {})
    for version, blockers in [(1, {}), (2, {"unknown_calls":["call-1"]}), (2, {"turns":["turn-1"]})]:
        with pytest.raises(DomainError):
            verify_transition(state, "sealed", version, blockers)
    with pytest.raises(DomainError):
        verify_transition(SimpleNamespace(mode="open",version=2), "sealed", 2, {})


def test_snapshot_volumes_keep_legacy_compatibility_and_persist_qdrant(monkeypatch):
    monkeypatch.syspath_prepend(str(next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())/"scripts"/"ops"))
    import volume_snapshot as snapshot

    assert snapshot.supported_volumes(snapshot.BASE_VOLUMES)
    assert snapshot.supported_volumes(snapshot.VOLUMES)
    extended = (*snapshot.VOLUMES, "qdrant-memory")
    assert snapshot.supported_volumes(extended)
    assert not snapshot.supported_volumes((*extended, "sandbox-control"))
    assert snapshot.attachment_key("/mnt/bind/2025/report.csv") == "2025/report.csv"
    assert snapshot.attachment_key("/workspaces/ws/file.csv") is None
    with pytest.raises(ValueError):
        snapshot.attachment_key("/mnt/bind/../readonly/file.csv")
