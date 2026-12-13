"""Internal workspace-files MCP and Turn-level read-only file tools."""

import hashlib
import json
import os
from math import floor
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import select

from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.infrastructure.filesystem.uploads import PREVIEW_CHARS
from finance_multiagent.infrastructure.filesystem.uploads import bounded_text

TOKEN_CHARS = floor(40000 * 1.8)
TOOLS = (
    {
        "name": "files.list",
        "description": "列出当前工作区活动文件",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        },
    },
    {
        "name": "files.read",
        "description": "按 file_id 与可选 sha256 读取上传原件",
        "input_schema": {
            "type": "object",
            "properties": {"file_id": {"type": "string"}, "sha256": {"type": "string"}},
            "required": ["file_id"],
        },
    },
    {
        "name": "files.parse_pdf",
        "description": "提取 PDF 文本，供本轮引用",
        "input_schema": {
            "type": "object",
            "properties": {"file_id": {"type": "string"}, "sha256": {"type": "string"}},
            "required": ["file_id"],
        },
    },
)


def discovered_tools():
    return [{**item, "capabilities": ["files"]} for item in TOOLS]


def invoke(session, workspace_id, original_name, params):
    params = params or {}
    if original_name == "files.list":
        return list_files(session, workspace_id, params.get("path") or "")
    if original_name == "files.read":
        return read_file(session, workspace_id, params.get("file_id"), params.get("sha256"))
    if original_name == "files.parse_pdf":
        return parse_pdf(session, workspace_id, params.get("file_id"), params.get("sha256"))
    raise DomainError("unknown_tool", "未知的工作区文件工具")


def list_files(session, workspace_id, prefix=""):
    stmt = select(File).where(File.workspace_id == workspace_id, File.removed_at.is_(None))
    rel = (prefix or "").replace("\\", "/").strip("/")
    if rel:
        stmt = stmt.where((File.path == rel) | File.path.startswith(rel + "/"))
    rows = session.scalars(stmt.order_by(File.path, File.id)).all()
    return {
        "items": [
            {
                "file_id": encode_id("file", row.id),
                "path": row.path,
                "name": row.name,
                "mime": row.mime,
                "size_bytes": row.size_bytes,
                "sha256": row.sha256,
            }
            for row in rows
        ]
    }


def read_file(session, workspace_id, file_id, sha256=None):
    with verified_stream(session, workspace_id, file_id, sha256) as (row, stream):
        if row.mime and row.mime.startswith("text/"):
            text, truncated = bounded_text(stream, TOKEN_CHARS)
        else:
            payload = stream.read(PREVIEW_CHARS + 1)
            text = payload[:PREVIEW_CHARS].decode("utf-8", errors="replace")
            truncated = len(payload) > PREVIEW_CHARS
    return {
        "file_id": encode_id("file", row.id),
        "name": row.name,
        "path": row.path,
        "mime": row.mime,
        "sha256": row.sha256,
        "text": text,
        "truncated": truncated,
        "size_bytes": row.size_bytes,
    }


def parse_pdf(session, workspace_id, file_id, sha256=None):
    with verified_stream(session, workspace_id, file_id, sha256) as (row, stream):
        if row.mime != "application/pdf":
            raise DomainError("unsupported_media_type", "仅 PDF 可解析")
        text, truncated, pages, pages_read = _pdf_text(stream)
    return {
        "file_id": encode_id("file", row.id),
        "name": row.name,
        "sha256": row.sha256,
        "text": text,
        "truncated": truncated,
        "pages": pages,
        "pages_read": pages_read,
    }


@contextmanager
def verified_stream(session, workspace_id, file_id, sha256=None):
    if not file_id:
        raise DomainError("invalid_argument", "缺少 file_id")
    row = session.get(File, parse_id("file", file_id, "附件不存在"))
    if row is None or row.workspace_id != workspace_id:
        raise DomainError("not_found", "附件不存在或不属于当前工作区", {"file_id": file_id})
    from finance_multiagent.application.provenance.evidence import require_receipts
    from finance_multiagent.application.provenance.evidence import source_receipts
    require_receipts(session, source_receipts(session, [file_id], workspace_id))
    with Path(row.storage_uri).open("rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if sha256 and sha256 != digest:
            raise DomainError("conflict", "附件哈希与绑定值不一致", {"file_id": file_id})
        if row.sha256 and digest != row.sha256:
            raise DomainError("internal_error", "文件内容与记录的哈希不一致")
        stream.seek(0)
        yield row, stream
        after = os.fstat(stream.fileno())
        if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns:
            raise DomainError("input_fingerprint_mismatch", "读取期间文件发生变化")


def _pdf_text(stream):
    from pypdf import PdfReader

    pages = PdfReader(stream).pages
    total = len(pages)
    parts, remaining = [], TOKEN_CHARS
    for pages_read, page in enumerate(pages, start=1):
        piece = ("\n" if pages_read > 1 else "") + (page.extract_text() or "")
        parts.append(piece[:remaining])
        # Each following page contributes at least its separator.
        if len(piece) > remaining or (len(piece) == remaining and pages_read < total):
            return "".join(parts), True, total, pages_read
        remaining -= len(piece)
    return "".join(parts), False, total, total


def leader_tools(turn):
    workspace_id = turn.workspace_id

    def list_invoke(args):
        from finance_multiagent.infrastructure.persistence.session import session_factory

        with session_factory()() as session:
            return json.dumps(list_files(session, workspace_id, (args or {}).get("path") or ""), ensure_ascii=False)

    def read_invoke(args):
        from finance_multiagent.infrastructure.persistence.session import session_factory

        with session_factory()() as session:
            from finance_multiagent.harness.capabilities.context.history import wrap_untrusted

            payload = read_file(session, workspace_id, (args or {}).get("file_id"), (args or {}).get("sha256"))
            return wrap_untrusted("files.read", json.dumps(payload, ensure_ascii=False))

    def parse_invoke(args):
        from finance_multiagent.infrastructure.persistence.session import session_factory

        with session_factory()() as session:
            from finance_multiagent.harness.capabilities.context.history import wrap_untrusted

            payload = parse_pdf(session, workspace_id, (args or {}).get("file_id"), (args or {}).get("sha256"))
            return wrap_untrusted("files.parse_pdf", json.dumps(payload, ensure_ascii=False))

    return [
        ToolCall("files_list", TOOLS[0]["description"], TOOLS[0]["input_schema"], list_invoke),
        ToolCall("files_read", TOOLS[1]["description"], TOOLS[1]["input_schema"], read_invoke),
        ToolCall("files_parse_pdf", TOOLS[2]["description"], TOOLS[2]["input_schema"], parse_invoke),
    ]
