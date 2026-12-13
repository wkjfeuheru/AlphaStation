from types import SimpleNamespace
from pathlib import Path
from uuid import uuid4

import pytest

from finance_multiagent.application.sources import service as registry
from finance_multiagent.application.sources.normalize import normalize_invocation
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id


def _record(raw, server_id="fuyao"):
    return normalize_invocation(
        server_id=server_id, original_name="lookup", params={}, raw=raw, endpoint="https://fixture.test/mcp"
    )


def test_large_result_offloads_to_workspace_and_xor(tmp_path):
    session = SimpleNamespace(add=lambda *_: None, flush=lambda: None)
    raw = {"note": "甲" * 80_000}
    record = _record(raw)
    thread, call = uuid4(), "tc_offload1"
    ident, ref = registry._insert_provenance(
        session,
        record,
        SimpleNamespace(name="fuyao"),
        uuid4(),
        None,
        None,
        None,
        "task",
        tool_call_id=call,
        thread_id=thread,
        workspace_root=tmp_path,
    )
    row = SimpleNamespace(
        result_artifact_ref=ref,
        raw_result=None,
        result_hash=record["result_hash"],
        workspace_id=uuid4(),
    )
    assert ref["path"].endswith(f"{call}.json")
    assert ref["tokens"] > 40_000
    assert (tmp_path / "threads" / encode_id("th", thread) / "tool_results" / f"{call}.json").is_file()
    loaded = registry.read_provenance_result(session, row)
    assert loaded == raw
    row.result_hash = "deadbeef"
    with pytest.raises(DomainError) as caught:
        registry.read_provenance_result(session, row)
    assert caught.value.code == "provenance_incomplete"
    assert ident.startswith("prv_")


def test_offload_filename_stays_inside_tool_results(tmp_path):
    session = SimpleNamespace(add=lambda *_: None, flush=lambda: None)
    thread, call = uuid4(), "../../outside/evil"
    _, ref = registry._insert_provenance(
        session,
        _record({"note": "甲" * 80_000}),
        SimpleNamespace(name="fuyao"),
        uuid4(),
        None,
        None,
        None,
        "task",
        tool_call_id=call,
        thread_id=thread,
        workspace_root=tmp_path,
    )
    folder = (tmp_path / "threads" / encode_id("th", thread) / "tool_results").resolve()
    path = Path(ref["path"]).resolve()
    assert path.parent == folder
    assert path.is_file()
    assert ref["tool_call_id"] == call
    assert registry._safe_result_filename("tc_safe-1") == "tc_safe-1"


def test_never_evict_stays_inline(tmp_path):
    session = SimpleNamespace(add=lambda row: setattr(session, "row", row), flush=lambda: None)
    raw = {"note": "x" * 80_000}
    record = _record(raw, server_id="workspace-files")
    record["tool"] = "workspace-files::files.read"
    registry._insert_provenance(
        session,
        record,
        SimpleNamespace(name="workspace-files"),
        uuid4(),
        None,
        None,
        None,
        "leader",
        tool_call_id="tc_keep",
        thread_id=uuid4(),
        workspace_root=tmp_path,
    )
    assert session.row.raw_result is not None
    assert session.row.result_artifact_ref is None


def test_cap_records_truncated_bytes(monkeypatch):
    monkeypatch.setattr(registry, "MAX_RESULT_BYTES", 80)
    raw, extra = registry._cap_result({"blob": "x" * 200})
    assert extra > 0
    assert raw["truncated"] is True
    assert raw["truncated_bytes"] == extra
    assert "preview" in raw
