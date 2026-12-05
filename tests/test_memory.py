import threading
from pathlib import Path
from uuid import uuid4

import pytest

from finance_multiagent.core.domain import DomainError
from finance_multiagent.core.ids import encode_id
from finance_multiagent.knowledge import memory


def test_user_and_workspace_scopes_share_memory_file(tmp_path: Path):
    memory.write(root=tmp_path, scope="workspace", content="工作区偏好")
    row = memory.read(root=tmp_path, scope="user")
    assert "工作区偏好" in row["content"]
    assert row["version"] == 1
    assert (tmp_path / "memory.md").is_file()


def test_replace_requires_matching_version(tmp_path: Path):
    memory.write(root=tmp_path, scope="agent_md", content="角色")
    with pytest.raises(DomainError) as caught:
        memory.write(root=tmp_path, scope="agent_md", content="覆盖", mode="replace", expected_version=9)
    assert caught.value.code == "conflict"
    assert caught.value.details["version"] == 1
    updated = memory.write(root=tmp_path, scope="agent_md", content="覆盖", mode="replace", expected_version=1)
    assert updated["version"] == 2
    assert memory.read(root=tmp_path, scope="agent_md")["content"] == "覆盖"


def test_promote_whitelist_and_required_summary(tmp_path: Path):
    thread = uuid4()
    memory.write(root=tmp_path, scope="thread", content="本轮结论", thread_id=thread)
    with pytest.raises(DomainError) as caught:
        memory.promote(root=tmp_path, source="thread", target="workspace", summary="", thread_id=thread)
    assert caught.value.code == "invalid_argument"
    with pytest.raises(DomainError) as caught:
        memory.promote(root=tmp_path, source="workspace", target="thread", summary="不行", thread_id=thread)
    assert caught.value.code == "forbidden"
    memory.promote(root=tmp_path, source="thread", target="agent_md", summary="晋升到角色", thread_id=thread)
    memory.promote(root=tmp_path, source="agent_md", target="workspace", summary="晋升到工作区", thread_id=thread)
    assert "本轮结论" in memory.read(root=tmp_path, scope="workspace")["content"]
    hits = memory.search(root=tmp_path, query="本轮", thread_id=thread)
    assert {item["scope"] for item in hits} >= {"thread", "agent_md", "workspace"}


def test_write_budget_rejects_without_truncating(tmp_path: Path):
    memory.write(root=tmp_path, scope="agent_md", content="短")
    with pytest.raises(DomainError) as caught:
        memory.write(root=tmp_path, scope="agent_md", content="x" * 12000)
    assert caught.value.code == "budget_exceeded"
    assert memory.read(root=tmp_path, scope="agent_md")["content"] == "短"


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
    assert held.wait(1)
    with pytest.raises(DomainError) as caught:
        memory.write(root=tmp_path, scope="workspace", content="冲突")
    assert caught.value.code == "memory_busy"
    done.set()
    worker.join()


def test_thread_files_are_isolated(tmp_path: Path):
    a, b = uuid4(), uuid4()
    memory.write(root=tmp_path, scope="thread", content="A", thread_id=a)
    assert encode_id("th", a) in str(memory.path_for(tmp_path, "thread", a))
    assert memory.read(root=tmp_path, scope="thread", thread_id=b)["content"] == ""
