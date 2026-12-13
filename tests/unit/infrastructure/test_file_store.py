import hashlib
from io import BytesIO

import pytest

from finance_multiagent.infrastructure.filesystem.uploads import FileStore
from finance_multiagent.infrastructure.filesystem.uploads import PREVIEW_CHARS
from finance_multiagent.infrastructure.filesystem.uploads import preview_prefix


def test_write_stream_hashes_and_counts_chunks(tmp_path):
    payload = b"report-body" * 200_000
    store = FileStore()
    digest, size = store.write_stream(tmp_path, "file-id", BytesIO(payload))
    assert digest == hashlib.sha256(payload).hexdigest()
    assert size == len(payload)
    assert store.read(store.uri_for(tmp_path, "file-id")) == payload


def test_write_stream_removes_partial_file_on_overflow(tmp_path):
    store = FileStore()
    with pytest.raises(ValueError, match="payload_too_large"):
        store.write_stream(tmp_path, "too-large", BytesIO(b"123456"), max_bytes=5)
    assert not store.uri_for(tmp_path, "too-large").exists()


def test_preview_prefix_reads_only_prefix_and_rewinds():
    stream = BytesIO(b"a" * (PREVIEW_CHARS * 4 + 1))
    text, truncated = preview_prefix("text/plain", stream)
    assert truncated is True
    assert text == "a" * PREVIEW_CHARS
    assert stream.tell() == 0


def test_preview_prefix_skips_unpreviewable_without_consuming():
    stream = BytesIO(b"\x89PNG")
    assert preview_prefix("image/png", stream) is None
    assert stream.tell() == 0


def test_streamed_preview_handles_nuls_and_multibyte_boundaries():
    from io import BytesIO
    from finance_multiagent.infrastructure.filesystem.uploads import bounded_text
    payload = bytes(9000) + "好啊吧".encode()
    assert bounded_text(BytesIO(payload), 2) == ("好啊", True)
    assert bounded_text(BytesIO(payload), 3) == ("好啊吧", False)


@pytest.mark.parametrize(("pages", "limit", "expected", "read", "truncated"), [
    ([], 8, "", 0, False),
    (["", "", ""], 1, "\n", 2, True),
    (["", "", ""], 2, "\n\n", 3, False),
    (["abc", "def", "ghi"], 5, "abc\nd", 2, True),
])
def test_pdf_reports_real_pages_and_truncation(tmp_path, monkeypatch, pages, limit, expected, read, truncated):
    from types import SimpleNamespace
    from uuid import uuid4
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.workspaces import tool_files as workspace_files

    path = tmp_path / "document.pdf"
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for content in pages:
        page = writer.add_blank_page(width=200, height=200)
        if content:
            page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf ({content}) Tj ET".encode())
            page[NameObject("/Contents")] = stream
    writer.write(str(path))
    row = SimpleNamespace(id=uuid4(), workspace_id=uuid4(), storage_uri=path, name=path.name,
                          mime="application/pdf", sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    session = SimpleNamespace(get=lambda *_: row, scalars=lambda *_: [])
    monkeypatch.setattr(workspace_files, "TOKEN_CHARS", limit)
    result = workspace_files.invoke(session, row.workspace_id, "files.parse_pdf", {"file_id": encode_id("file", row.id)})
    assert (result["text"], result["pages"], result["pages_read"], result["truncated"]) == (
        expected, len(pages), read, truncated)
