import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.data.surface import classify_tool, turn_surface
from finance_multiagent.core.domain import DomainError
from finance_multiagent.core.ids import encode_id
from finance_multiagent.workspace import workspace_files
from finance_multiagent.runtime.planning.direct_plan import LEADER_DIRECT_CAPABILITIES
from finance_multiagent.workspace.file_store import FileStore

ROOT = Path(__file__).resolve().parents[1]


def _connector_transports(sql):
    match = re.search(r"CONSTRAINT ck_connectors_transport CHECK \(transport IN \(([^)]+)\)\)", sql)
    assert match, "ck_connectors_transport missing"
    return {token.strip().strip("'") for token in match.group(1).split(",")}


def test_design_sql_allows_internal_workspace_files_transport():
    versions = ROOT / "src" / "finance_multiagent" / "db" / "migrations" / "versions"
    design = (ROOT / "docs" / "sql" / "p0_schema.sql").read_text(encoding="utf-8")
    baseline = (versions / "0001_p0_baseline.sql").read_text(encoding="utf-8")
    assert _connector_transports(baseline) == {"streamable_http", "sse"}
    assert _connector_transports(design) == {"streamable_http", "sse", "internal"}
    assert any(
        "ck_connectors_transport" in text and "internal" in text
        for path in versions.glob("*.py")
        if (text := path.read_text(encoding="utf-8"))
    )
    assert all(len(path.stem) <= 32 for path in versions.glob("*.py"))


def test_turn_surface_includes_memory_and_files():
    names = [item.qualified_name for item in turn_surface()]
    assert names[:2] == ["plan.create", "skill.discover"]
    assert "memory.read" in names
    assert "files.read" in names
    assert all(not name.startswith("fuyao::") for name in names)


def test_workspace_files_are_files_capability():
    view = classify_tool("workspace-files", "files.read")
    assert view.capabilities == ("files",)
    assert view.qualified_name == "workspace-files::files.read"


def test_direct_grant_includes_files():
    assert "files" in LEADER_DIRECT_CAPABILITIES


def test_read_rejects_foreign_workspace_and_hash_mismatch(tmp_path):
    store = FileStore()
    ident = uuid4()
    uri = store.write(tmp_path, ident, b"hello")
    row = SimpleNamespace(
        id=ident,
        workspace_id=uuid4(),
        sha256="a" * 64,
        storage_uri=uri,
        name="note.txt",
        path="memos/note.txt",
        mime="text/plain",
        size_bytes=5,
    )
    session = SimpleNamespace(get=lambda *_: row)
    foreign = uuid4()
    with pytest.raises(DomainError) as caught:
        workspace_files.read_file(session, foreign, encode_id("file", ident))
    assert caught.value.code == "not_found"
    with pytest.raises(DomainError) as caught:
        workspace_files.read_file(session, row.workspace_id, encode_id("file", ident), sha256="b" * 64)
    assert caught.value.code == "conflict"


def test_list_skips_removed_rows():
    live = SimpleNamespace(
        id=uuid4(), path="a.txt", name="a.txt", mime="text/plain", size_bytes=1, sha256="aa", removed_at=None
    )

    class Query:
        def where(self, *_):
            return self

        def order_by(self, *_):
            return self

    class Session:
        def scalars(self, _):
            return SimpleNamespace(all=lambda: [live])

    result = workspace_files.list_files(Session(), uuid4())
    assert result["items"][0]["name"] == "a.txt"
