from finance_multiagent.application.workspaces.legacy_notes import workspace_root
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.workspaces import service as workspaces
from finance_multiagent.application.workspaces.roots import RootPolicy


def _archived(tmp_path=None, bound=False):
    ident = uuid4()
    root = None
    if bound and tmp_path is not None:
        root = str(tmp_path / "bound")
        Path(root).mkdir()
    return SimpleNamespace(
        id=ident, name="旧研究", status="archived", root_path=root, owner_id=uuid4(),
    )


def test_delete_route_is_registered():
    from finance_multiagent.application.api.workspaces import router

    found = [
        route for route in router.routes
        if getattr(route, "path", None) == "/api/v1/workspaces/{ws_id}"
        and "DELETE" in getattr(route, "methods", set())
    ]
    assert found, "archived workspaces need DELETE /api/v1/workspaces/{ws_id}"


def test_delete_rejects_active_workspace(monkeypatch):
    session = Mock()
    row = SimpleNamespace(id=uuid4(), status="active", name="在研", root_path=None)
    monkeypatch.setattr(workspaces, "current_user", lambda _: SimpleNamespace(id=uuid4(), role="member"))
    monkeypatch.setattr(workspaces, "owned_workspace", lambda *args, **kwargs: row)
    with pytest.raises(DomainError) as caught:
        workspaces.delete_workspace.__wrapped__(session, encode_id("ws", row.id), "req")
    assert caught.value.code == "conflict"
    session.delete.assert_not_called()
    session.commit.assert_not_called()


def test_delete_archived_clears_rows_then_storage(monkeypatch, tmp_path):
    session = Mock()
    session.scalar.return_value = None
    row = _archived()
    actor = SimpleNamespace(id=uuid4(), role="member")
    snapshot = {
        "file_uris": [str(tmp_path / "blob")],
        "artifact_uris": ["s3://bucket/artifacts/x.json"],
        "thread_ids": [uuid4()],
        "turn_ids": [uuid4()],
        "plan_ids": [uuid4()],
        "task_ids": [uuid4()],
        "run_ids": [uuid4()],
    }
    monkeypatch.setattr(workspaces, "current_user", lambda _: actor)
    monkeypatch.setattr(workspaces, "owned_workspace", lambda *args, **kwargs: row)
    monkeypatch.setattr(workspaces, "collect_workspace_purge", lambda *_: snapshot)
    monkeypatch.setattr(workspaces, "record", lambda *args, **kwargs: None)
    workspaces.delete_workspace.__wrapped__(session, encode_id("ws", row.id), "req-1")

    session.execute.assert_called()
    session.delete.assert_called_once_with(row)
    session.commit.assert_called_once()
    queued = [call.args[1] for call in session.execute.call_args_list if "INSERT INTO storage_reclamations" in str(call.args[0])]
    assert {item["kind"] for item in queued} == {"workspace_files","workspace_objects","workspace_checkpoints"}
    assert all(item["target"] == row.id for item in queued)
    import json
    checkpoint_job = next(item for item in queued if item["kind"] == "workspace_checkpoints")
    assert json.loads(checkpoint_job["manifest"])["tasks"] == [str(item) for item in snapshot["task_ids"]]
    sql = " ".join(str(call.args[0]) for call in session.execute.call_args_list)
    for table in (
        "approvals", "artifacts", "files", "jobs", "task_runs", "task_dependencies",
        "tasks", "turns", "turn_events", "plan_events", "plans", "threads",
        "provenance_records", "cost_ledger",
    ):
        assert table in sql


def test_delete_archived_blocks_retained_knowledge(monkeypatch):
    session = Mock()
    row = _archived()
    session.scalar.side_effect = [None, None, row.id]
    monkeypatch.setattr(workspaces, "current_user", lambda _: SimpleNamespace(id=uuid4(), role="member"))
    monkeypatch.setattr(workspaces, "owned_workspace", lambda *args, **kwargs: row)

    with pytest.raises(DomainError) as caught:
        workspaces.delete_workspace.__wrapped__(session, encode_id("ws", row.id), "req")

    assert caught.value.code == "evidence_dependency"
    session.execute.assert_not_called()
    session.delete.assert_not_called()
    session.commit.assert_not_called()


def test_purge_storage_removes_isolation_volume_and_blobs(tmp_path):
    ident = uuid4()
    policy = RootPolicy(str(tmp_path / "workspaces"), ())
    volume = Path(policy.data_root) / str(ident)
    (volume / "threads" / "th_demo").mkdir(parents=True)
    (volume / "memory.md").write_text("偏好", encoding="utf-8")
    blob = volume / "memos" / ".store" / "file-1"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"note")
    leftover = tmp_path / "other-workspace" / "keep.txt"
    leftover.parent.mkdir()
    leftover.write_text("keep", encoding="utf-8")
    workspaces.purge_files(ident, [], policy)
    assert not volume.exists()
    assert leftover.read_text(encoding="utf-8") == "keep"


def test_purge_storage_bound_root_keeps_user_files(tmp_path, monkeypatch):
    from finance_multiagent.infrastructure.filesystem.workspace import HostFS

    ident = uuid4()
    bound = tmp_path / "research-folder"
    monkeypatch.setattr(HostFS, "mount_points", lambda _: [str(bound)])
    store = bound / "memos" / ".store"
    store.mkdir(parents=True)
    file_id = uuid4()
    blob = store / str(file_id)
    blob.write_bytes(b"copied")
    neighbor = store / "personal"
    neighbor.write_bytes(b"mine")
    (bound / "threads" / "th_demo").mkdir(parents=True)
    (bound / "threads" / "th_demo" / "scratchpad.md").write_text("会话草稿", encoding="utf-8")
    (bound / "memory.md").write_text("工作区记忆", encoding="utf-8")
    original = bound / "年报.pdf"
    original.write_bytes(b"%PDF")
    workspaces.purge_files(ident, [(file_id, str(blob), sha256(b"copied").hexdigest())],
                           RootPolicy(str(tmp_path / "workspaces"), (str(bound),)))
    assert original.read_bytes() == b"%PDF"
    assert not blob.exists()
    assert (bound / "threads" / "th_demo" / "scratchpad.md").read_text(encoding="utf-8") == "会话草稿"
    assert (bound / "memory.md").read_text(encoding="utf-8") == "工作区记忆"
    assert neighbor.read_bytes() == b"mine"


def test_purge_preserves_changed_file_and_linked_directory(tmp_path, monkeypatch):
    from finance_multiagent.infrastructure.filesystem.workspace import HostFS
    bound = tmp_path / "bound"
    bound.mkdir()
    monkeypatch.setattr(HostFS, "mount_points", lambda _: [str(bound)])
    private = tmp_path / "private"
    outside = tmp_path / "outside"
    (outside / ".store").mkdir(parents=True)
    ident = uuid4()
    target = outside / ".store" / str(ident)
    target.write_bytes(b"retained")
    try:
        (bound / "memos").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable on this host")
    row = SimpleNamespace(id=uuid4(), root_path=str(bound))
    file_uri = bound / "memos" / ".store" / str(ident)
    def purge(checksum):
        with pytest.raises(DomainError):
            workspaces.purge_files(row.id, [(ident, str(file_uri), checksum)], RootPolicy(str(private), (str(bound),)))
    purge(sha256(b"retained").hexdigest())
    assert target.read_bytes() == b"retained"
    (bound / "memos").unlink()
    file_uri.parent.mkdir(parents=True)
    file_uri.write_bytes(b"changed")
    purge(sha256(b"retained").hexdigest())
    assert file_uri.read_bytes() == b"changed"


def test_new_bound_memory_cannot_fall_back_to_user_directory(tmp_path, monkeypatch):
    from finance_multiagent.infrastructure.filesystem import legacy_memory as memory
    bound = tmp_path / "user"
    bound.mkdir()
    (bound / "memory.md").write_text("personal")
    row = SimpleNamespace(id=uuid4(), root_path=str(bound), bound_memory_private=True)
    session = Mock()
    session.get.return_value = row
    monkeypatch.setenv("WORKSPACE_DATA_ROOT", str(tmp_path / "private"))
    new_root = workspace_root(session, row.id)
    assert memory.read(root=new_root, scope="workspace")["content"] == ""
    assert (bound / "memory.md").read_text() == "personal"
    row.bound_memory_private = False
    assert workspace_root(session, row.id) == str(bound)


def test_purge_object_store_removes_workspace_prefixes():
    ident = uuid4()
    removed = []

    class Store:
        def list_objects(self, bucket, prefix=None, recursive=False, include_version=False):
            assert include_version
            name = prefix if prefix and not prefix.endswith("/") else (prefix or "") + "a.json"
            return [SimpleNamespace(object_name=name, version_id="v1")]

        def remove_object(self, bucket, name, version_id=None):
            removed.append((name, version_id))

    workspaces.purge_object_store(ident, ["s3://finance-artifacts/extra/one.json"], store=Store(), bucket="finance-artifacts")
    names = {name for name, _ in removed}
    assert any(name.startswith(f"artifacts/{ident.hex}/") for name in names)
    assert any(name.startswith(f"report-renders/{ident.hex}/") for name in names)
    assert any(name.startswith(f"provenance/{ident.hex}/") for name in names)
    assert ("extra/one.json", "v1") in removed or "extra/one.json" in names
