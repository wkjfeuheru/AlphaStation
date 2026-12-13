from hashlib import sha256
from pathlib import Path

import yaml
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.workspaces import knowledge_cleanup as cleanup
from finance_multiagent.infrastructure.filesystem.workspace import HostFS


def test_default_deployment_separates_api_and_worker():
    root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
    services = yaml.safe_load((root / "docker-compose.yml").read_text("utf8"))["services"]
    assert "job-worker" not in services
    api = services["api"]
    worker = services["worker"]
    assert "finance_multiagent.composition.web:app" in api["command"]
    assert worker["command"][-1] == "worker"
    assert worker["image"] == api["image"]
    assert worker["volumes"] == api["volumes"]
    assert "worker-ready" not in str(api["healthcheck"])
    assert "worker-ready" in str(worker["healthcheck"])
    assert api["environment"]["WORKSPACE_BIND_ROOTS"] == "/mnt/bind,/mnt/readonly"
    assert any(vol.endswith(":/mnt/bind") for vol in api["volumes"])
    assert any(vol.endswith(":/mnt/readonly:ro") for vol in api["volumes"])
    assert "sandbox-inputs:/staging" in api["volumes"]


@pytest.fixture
def upload(tmp_path, monkeypatch):
    ws, ident = uuid4(), uuid4()
    root = tmp_path / "bound"
    directory = root / "research" / "memos" / ".store"
    directory.mkdir(parents=True)
    path = directory / str(ident)
    path.write_bytes(b"original")
    monkeypatch.setenv("WORKSPACE_BIND_ROOTS", str(root))
    monkeypatch.setattr(HostFS, "mount_points", lambda _: [str(root)])
    row = SimpleNamespace(workspace_id=ws, origin="upload", id=ident, sha256=sha256(b"original").hexdigest(),
                          storage_uri=str(path), removed_at=None, preview_text="preview")
    session = Mock()
    session.get.return_value = row
    session.scalar.return_value = None
    monkeypatch.setattr(cleanup, "impact", lambda *_: {"blocked":False, "snapshot":"v"})
    monkeypatch.setattr(cleanup, "_job", lambda s,w,k,t,p: SimpleNamespace(workspace_id=w,target_id=t,id=uuid4(),progress=p))
    job = cleanup.request_deletion(session, SimpleNamespace(archived_at=True,file_hash=row.sha256), row, "v")
    return path, session, job, row


@pytest.mark.parametrize("fault", ["missing", "changed", "unmounted"])
def test_worker_never_certifies_unverified_upload(upload, monkeypatch, fault):
    path, session, job, row = upload
    if fault == "missing":
        path.unlink()
    elif fault == "changed":
        path.write_bytes(b"replacement")
    else:
        monkeypatch.setattr(HostFS, "mount_points", lambda _: [])
    with pytest.raises((DomainError, OSError)):
        cleanup._remove_upload(session, job)
    assert job.progress["objects"]["upload"] == "pending" and row.removed_at is None
    if fault != "missing":
        assert path.is_file()


def test_worker_retries_after_staging_and_after_unlink(upload):
    path, session, job, row = upload
    cleanup._remove_upload(session, job)
    assert not path.exists() and job.progress["objects"]["upload"] == "staged"
    staged_progress = job.progress.copy()
    cleanup._remove_upload(session, job)
    assert list(path.parent.iterdir()) == []
    job.progress = staged_progress  # Database transaction lost after unlink.
    cleanup._remove_upload(session, job)
    assert job.progress["objects"]["upload"] == "removed" and row.removed_at


def test_upload_audit_flush_failure_rolls_back_and_removes_only_new_bytes(tmp_path, monkeypatch):
    from io import BytesIO
    from finance_multiagent.application.workspaces import files

    user = SimpleNamespace(id=uuid4())
    workspace = SimpleNamespace(id=uuid4(), status="active", root_path=None)
    db = Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(files, "current_user", lambda _: user)
    monkeypatch.setattr(files, "owned_workspace", lambda *args, **kw: workspace)
    monkeypatch.setattr(files, "fs_root", lambda *_: tmp_path)
    neighbor = files.STORE.uri_for(tmp_path, uuid4())
    neighbor.parent.mkdir(parents=True)
    neighbor.write_bytes(b"keep")
    monkeypatch.setattr(files, "record", Mock(side_effect=RuntimeError("audit flush failed")))

    with pytest.raises(RuntimeError, match="audit flush failed"):
        files._upload_file(db, "ws", None, "source.txt", "text/plain", BytesIO(b"new"), "request")

    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    assert list(neighbor.parent.iterdir()) == [neighbor]
    assert neighbor.read_bytes() == b"keep"


def test_upload_mirror_failure_removes_new_immutable_copy(tmp_path, monkeypatch):
    from io import BytesIO
    from finance_multiagent.application.workspaces import files
    from finance_multiagent.infrastructure.filesystem import files as core_files
    user = SimpleNamespace(id=uuid4())
    workspace = SimpleNamespace(id=uuid4(), status="active", root_path=None)
    db = Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(files, "current_user", lambda _: user)
    monkeypatch.setattr(files, "owned_workspace", lambda *args, **kw: workspace)
    monkeypatch.setattr(files, "fs_root", lambda *_: tmp_path)
    monkeypatch.setattr(core_files, "project_write", Mock(side_effect=OSError("disk full")))
    with pytest.raises(DomainError):
        files._upload_file(db, "ws", None, "source.txt", "text/plain", BytesIO(b"new"), "request")
    assert not list(tmp_path.rglob("*")) or not any(p.is_file() for p in tmp_path.rglob("*"))
    db.commit.assert_not_called()
