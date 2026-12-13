"""Core file tools against an isolated PostgreSQL database and real filesystem."""
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.application.workspaces.tools import CoreContext
from finance_multiagent.application.workspaces.tools import tools_for
from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Plan

pytestmark = pytest.mark.skipif(os.getenv("FMA_CORE_TEST") != "1", reason="requires isolated core-tool database")


@pytest.fixture
def core(factory, planned, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_DATA_ROOT", str(tmp_path))
    with factory() as session:
        workspace = session.get(Plan, planned).workspace_id
    context = CoreContext(workspace, "test:" + str(uuid4()), lambda _: None)
    tools = {tool.name: tool for tool in tools_for(context)}
    def invoke(name, arguments, identity=None):
        token = tool_call_id.set(identity or str(uuid4()))
        try:
            return json.loads(tools[name].invoke(arguments))
        finally:
            tool_call_id.reset(token)
    return context, invoke, tmp_path / str(workspace)


def test_files_are_shared_versioned_and_idempotent(factory, core):
    context, invoke, root = core
    arguments = {"path": "研究/a.txt", "content": "alpha beta"}
    result = invoke("write", arguments, "write-1")
    assert "error" not in result, result
    assert invoke("write", arguments, "write-1") == result
    read = invoke("read", {"path": "研究/a.txt"})
    assert read["text"] == "alpha beta"
    assert invoke("write", {**arguments, "content": "changed"}, "write-1")["error"] == "idempotency_conflict"
    edited = invoke("edit", {"path": "研究/a.txt", "expected_sha256": read["sha256"],
                             "replacements": [{"old": "beta", "new": "gamma"}]})
    assert "error" not in edited, edited
    assert (root / "研究/a.txt").read_text(encoding="utf-8") == "alpha gamma"
    with factory() as session:
        files = session.scalars(select(File).where(File.workspace_id == context.workspace_id)).all()
        assert len(files) == 2
        assert sum(row.removed_at is None for row in files) == 1
        old = next(row for row in files if row.removed_at)
        from pathlib import Path
        assert Path(old.storage_uri).read_text() == "alpha beta"


def test_read_reference_cannot_cross_workspace(factory, planned, core):
    context, invoke, _ = core
    invoke("write", {"path": "file.txt", "content": "private"})
    with factory() as session:
        row = session.scalar(select(File).where(File.workspace_id == context.workspace_id))
        ref = "file_" + row.id.hex
    other = CoreContext(uuid4(), "other", lambda _: None)
    from finance_multiagent.application.workspaces.materials import read_reference
    from finance_multiagent.shared.errors import DomainError
    with factory() as session, pytest.raises(DomainError):
        read_reference(session, other, None, ref)


def test_stale_hash_returns_error_without_modifying_file(factory, core):
    _, invoke, root = core
    invoke("write", {"path": "a.txt", "content": "original"})
    result = invoke("edit", {"path": "a.txt", "expected_sha256": "0" * 64,
                             "replacements": [{"old": "original", "new": "bad"}]})
    assert result["error"] == "conflict"
    assert (root / "a.txt").read_text() == "original"


def test_path_alias_cannot_bypass_source_authorization(factory, core):
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolFile
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.clock import now
    from datetime import timedelta
    context, invoke, _ = core
    invoke("write", {"path": "report.txt", "content": "restricted"})
    with factory.begin() as session:
        tracked = session.get(WorkspaceToolFile, (context.workspace_id, "report.txt"))
        policy = SourcePolicy(id=uuid4(), workspace_id=context.workspace_id, source="fixture", tool="read", version=1,
            basis="test", use={"read": True, "retention": "response", "retention_days": 1}, valid_until=now()+timedelta(days=1), created_at=now())
        source = ProvenanceRecord(id=uuid4(), workspace_id=context.workspace_id, agent="main", source="fixture", created_at=now())
        session.add_all([policy, source])
        session.flush()
        session.add(ProvenanceAccess(provenance_id=source.id, policy_id=policy.id, workspace_id=context.workspace_id,
                                    expires_at=now()-timedelta(seconds=1), state="expired"))
        tracked.provenance_ids = ["prv_" + source.id.hex]
    for path in ("report.txt", "./report.txt"):
        assert "error" in invoke("read", {"path": path})


def test_orphan_prepared_write_is_rolled_back_before_new_owner_reads(factory, core, monkeypatch):
    from dataclasses import replace
    from finance_multiagent.application.workspaces import materials as tool_materials
    context, invoke, root = core
    original = invoke("write", {"path": "a.txt", "content": "before"})
    publish = tool_materials.publish_files
    class WorkerCrash(BaseException):
        pass
    def interrupted(*args, **kwargs):
        raise WorkerCrash("worker died after filesystem publication")
    monkeypatch.setattr(tool_materials, "publish_files", interrupted)
    with pytest.raises(WorkerCrash):
        invoke("write", {"path": "a.txt", "content": "after", "expected_sha256": original["sha256"]})
    assert (root / "a.txt").read_text() == "after"
    monkeypatch.setattr(tool_materials, "publish_files", publish)
    read = next(tool for tool in tools_for(replace(context, scope="new-owner")) if tool.name == "read")
    token = tool_call_id.set("recover-read")
    try:
        result = json.loads(read.invoke({"path": "a.txt"}))
    finally:
        tool_call_id.reset(token)
    assert result.get("text") == "before", result


def test_concurrent_agents_cannot_lose_an_update(factory, core):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    context, invoke, root = core
    initial = invoke("write", {"path": "shared.txt", "content": "initial"})
    gate = Barrier(2)
    def update(value):
        gate.wait(timeout=3)
        return invoke("write", {"path": "shared.txt", "content": value,
                                "expected_sha256": initial["sha256"]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, ["first", "second"]))
    assert sum("error" not in item for item in results) == 1
    assert sum(item.get("error") == "conflict" for item in results) == 1
    assert (root / "shared.txt").read_text() in {"first", "second"}


def test_uploaded_file_has_a_workspace_view_and_frozen_original(factory, planned, tmp_path, monkeypatch):
    from io import BytesIO
    from uuid import UUID
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.workspaces.files import upload_file
    monkeypatch.setenv("WORKSPACE_DATA_ROOT", str(tmp_path))
    with factory() as session:
        plan = session.get(Plan, planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            result = upload_file(session, encode_id("ws", plan.workspace_id), "notes.txt", "notes.txt", "text/plain",
                                 BytesIO(b"uploaded"), "upload-core-test")
        finally:
            actor_id.reset(marker)
        assert (tmp_path / str(plan.workspace_id) / "notes.txt").read_bytes() == b"uploaded"
        row = session.get(File, UUID(result["id"].removeprefix("file_")))
        assert row.storage_uri != str(tmp_path / str(plan.workspace_id) / "notes.txt")


def test_reference_pagination_reaches_text_beyond_legacy_preview(core):
    _, invoke, _ = core
    text = "x" * 80000 + "完整尾部"
    result = invoke("write", {"path": "long.txt", "content": text})
    page = invoke("read", {"ref": result["file_ids"][0], "offset": 79995, "limit": 20})
    assert page["text"] == "xxxxx完整尾部"
    assert not page["truncated"]


def test_frozen_file_version_remains_readable_after_edit(core):
    _, invoke, _ = core
    first = invoke("write", {"path": "version.txt", "content": "original"})
    invoke("write", {"path": "version.txt", "content": "updated", "expected_sha256": first["sha256"]})
    assert invoke("read", {"ref": first["file_ids"][0]}).get("text") == "original"


def test_bash_materials_are_full_bytes_not_read_previews(factory, core):
    from finance_multiagent.application.workspaces.materials import materialize_references
    context, invoke, _ = core
    text = "x" * 80000 + "完整尾部"
    result = invoke("write", {"path": "input.txt", "content": text})
    ref = result["file_ids"][0]
    with factory() as session:
        frozen = materialize_references(session, context, None, [ref])
    assert frozen[ref] == text.encode()


def test_ptc_cached_read_rechecks_its_source_receipts(factory, core):
    from types import SimpleNamespace
    from datetime import timedelta
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolFile
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.research.programs import returned
    context, invoke, _ = core
    invoke("write", {"path": "cached.txt", "content": "restricted"})
    source_id = uuid4()
    with factory.begin() as session:
        policy = SourcePolicy(id=uuid4(), workspace_id=context.workspace_id, source="fixture", tool="read", version=1,
            basis="test", use={"read": True, "retention": "response", "retention_days": 1}, valid_until=now()+timedelta(days=1), created_at=now())
        session.add_all([policy, ProvenanceRecord(id=source_id, workspace_id=context.workspace_id, agent="main", source="fixture", created_at=now())])
        session.flush()
        session.add(ProvenanceAccess(provenance_id=source_id, policy_id=policy.id, workspace_id=context.workspace_id,
            expires_at=now()+timedelta(hours=1), state="available"))
        session.get(WorkspaceToolFile, (context.workspace_id, "cached.txt")).provenance_ids = ["prv_" + source_id.hex]
    result = invoke("read", {"path": "cached.txt"})
    assert result.get("text") == "restricted", result
    cached = SimpleNamespace(tool="read", result=result, provenance_ids=result.get("provenance_ids", []))
    with factory.begin() as session:
        access = session.get(ProvenanceAccess, source_id)
        access.state, access.expires_at = "expired", now()-timedelta(seconds=1)
    with factory() as session, pytest.raises(DomainError):
        returned(session, cached)


def test_publication_error_is_rolled_back_before_returning_to_model(factory, core, monkeypatch):
    from finance_multiagent.application.workspaces import materials as tool_materials
    from finance_multiagent.shared.errors import DomainError
    context, invoke, root = core
    first = invoke("write", {"path": "rollback.txt", "content": "before"})
    def fail_publication(*args, **kwargs):
        raise DomainError("quota_exceeded", "Storage refused publication")
    monkeypatch.setattr(tool_materials, "publish_files", fail_publication)
    result = invoke("write", {"path": "rollback.txt", "content": "after", "expected_sha256": first["sha256"]})
    assert result["error"] == "quota_exceeded"
    assert (root / "rollback.txt").read_text() == "before"
    with factory() as session:
        assert not session.scalar(select(WorkspaceToolCall.id).where(
            WorkspaceToolCall.workspace_id == context.workspace_id, WorkspaceToolCall.status.in_(["running", "prepared"])))


def test_lost_commit_acknowledgement_does_not_undo_committed_files(factory, core, monkeypatch):
    from sqlalchemy.orm import Session
    from finance_multiagent.shared.errors import DomainError
    context, invoke, root = core
    original = Session.commit
    injected = []
    def commit_then_disconnect(session):
        target = any(isinstance(row, WorkspaceToolCall) and row.status == "succeeded" for row in session.dirty)
        original(session)
        if target and not injected:
            injected.append(True)
            raise DomainError("database_unavailable", "Lost commit acknowledgement")
    monkeypatch.setattr(Session, "commit", commit_then_disconnect)
    result = invoke("write", {"path": "committed.txt", "content": "committed"})
    assert injected and "error" not in result, result
    assert (root / "committed.txt").read_text() == "committed"
    with factory() as session:
        row = session.scalar(select(WorkspaceToolCall).where(WorkspaceToolCall.workspace_id == context.workspace_id))
        assert row.status == "succeeded"


def test_unrecoverable_orphan_is_not_returned_as_an_ordinary_tool_error(factory, core, monkeypatch):
    from finance_multiagent.application.workspaces import materials as tool_materials
    from finance_multiagent.application.workspaces import tool_execution
    from finance_multiagent.infrastructure.filesystem.files import ProjectFiles
    from finance_multiagent.shared.errors import DomainError
    context, invoke, _ = core
    class Crash(BaseException):
        pass
    def crash(*args, **kwargs):
        raise Crash()
    with monkeypatch.context() as patch:
        patch.setattr(tool_materials, "publish_files", crash)
        with pytest.raises(Crash):
            invoke("write", {"path": "orphan.txt", "content": "pending"})
    def cannot_rollback(*args, **kwargs):
        raise DomainError("conflict", "External file changed")
    with monkeypatch.context() as patch:
        patch.setattr(ProjectFiles, "abort", cannot_rollback)
        with pytest.raises(DomainError) as caught:
            invoke("read", {"path": "orphan.txt"})
        assert caught.value.code == "workspace_recovery_required"
    tool_execution.recover_workspace(context)
