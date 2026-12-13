from finance_multiagent.application.workspaces import legacy_notes
"""Historical file reads remain compatible after retiring file-memory mutations."""
import hashlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.filesystem import legacy_memory as memory


def test_user_and_workspace_scopes_read_the_same_legacy_file(tmp_path: Path):
    target = tmp_path / "memory.md"
    target.write_text("工作区偏好", encoding="utf-8")
    metadata = tmp_path / "memory.md.meta.json"
    metadata.write_text(json.dumps({"version": 7}), encoding="utf-8")
    original = target.read_bytes(), metadata.read_bytes()

    row = memory.read(root=tmp_path, scope="user")
    assert row == memory.read(root=tmp_path, scope="workspace")
    assert row["scope"] == "workspace"
    assert row["content"] == "工作区偏好"
    assert row["version"] == 7
    assert row["sha256"] == hashlib.sha256(original[0]).hexdigest()
    assert (target.read_bytes(), metadata.read_bytes()) == original


def test_legacy_file_without_metadata_has_zero_version(tmp_path: Path):
    (tmp_path / "agent.md").write_text("历史角色说明", encoding="utf-8")
    row = memory.read(root=tmp_path, scope="agent_md")
    assert row["content"] == "历史角色说明"
    assert row["version"] == 0


def test_file_lock_times_out_as_memory_busy(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(memory, "LOCK_WAIT", 0.2)
    held = threading.Event()
    done = threading.Event()

    def occupy():
        with memory._lock(tmp_path / "memory.md"):
            held.set()
            done.wait(2)

    worker = threading.Thread(target=occupy)
    worker.start()
    try:
        assert held.wait(1)
        with pytest.raises(DomainError) as caught:
            memory.read(root=tmp_path, scope="workspace")
        assert caught.value.code == "memory_busy"
    finally:
        done.set()
        worker.join()


def test_thread_files_are_isolated(tmp_path: Path):
    a, b = uuid4(), uuid4()
    path = memory.path_for(tmp_path, "thread", a)
    path.parent.mkdir(parents=True)
    path.write_text("历史会话内容", encoding="utf-8")
    assert encode_id("th", a) in str(path)
    assert memory.read(root=tmp_path, scope="thread", thread_id=a)["content"] == "历史会话内容"
    assert memory.read(root=tmp_path, scope="thread", thread_id=b)["content"] == ""


@pytest.mark.parametrize("scope", ["workspace", "agent_md"])
def test_historical_notes_api_reads_existing_files_and_handles_absent_files(
    tmp_path: Path, monkeypatch, scope,
):
    from finance_multiagent.application.workspaces import knowledge_requests as knowledge

    workspace = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(knowledge, "workspace", lambda session, ident: workspace)
    monkeypatch.setattr(legacy_notes, "workspace_root", lambda session, ident: str(tmp_path))
    assert knowledge.historical_notes("workspace-id", scope, None) == {
        "scope": scope, "content": "", "version": 0,
    }

    target = memory.path_for(tmp_path, scope)
    target.write_text("已有的历史记忆", encoding="utf-8")
    original = target.read_bytes()
    result = knowledge.historical_notes("workspace-id", scope, None)
    assert result["content"] == "已有的历史记忆"
    assert result["version"] == 0
    assert "path" not in result
    assert target.read_bytes() == original
