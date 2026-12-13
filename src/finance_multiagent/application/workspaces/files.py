import hashlib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finance_multiagent.application.workspaces.views import file_body
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import can_access_workspace
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import fs_root
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.filesystem.uploads import FileStore
from finance_multiagent.infrastructure.filesystem.uploads import MAX_BYTES
from finance_multiagent.infrastructure.filesystem.uploads import allowed_upload
from finance_multiagent.infrastructure.filesystem.uploads import normalize_relpath
from finance_multiagent.infrastructure.filesystem.uploads import preview_prefix
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed
from finance_multiagent.application.workspaces.service import _limit
from finance_multiagent.application.workspaces.service import policy_from_env

STORE = FileStore()


def _file_row(session, user, public_id) -> File:
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    row = session.get(File, parse_id("file", public_id, "文件不存在"))
    if row is None:
        raise DomainError("not_found", "文件不存在")
    workspace = session.get(Workspace, row.workspace_id)
    if workspace is None or not can_access_workspace(user, workspace):
        raise DomainError("not_found", "文件不存在")
    return row


def list_files(session: Session, public_ws, path, cursor, limit):
    user = current_user(session)
    workspace = owned_workspace(session, user, public_ws)
    limit = _limit(limit)
    stmt = select(File).where(File.workspace_id == workspace.id, File.removed_at.is_(None))
    prefix = (path or "").replace("\\", "/").strip("/")
    if prefix:
        stmt = stmt.where((File.path == prefix) | File.path.startswith(prefix + "/"))
    if cursor:
        parts = decode_cursor(cursor, 2)
        created, ident = typed(parts[0], "dt"), typed(parts[1], "uuid")
        stmt = stmt.where((File.created_at < created) | ((File.created_at == created) & (File.id < ident)))
    rows = session.scalars(stmt.order_by(File.created_at.desc(), File.id.desc()).limit(limit + 1)).all()
    rows, next_cursor = slice_page(rows, limit, ("created_at", "id"))
    return [file_body(row) for row in rows], next_cursor


def upload_file(session: Session, workspace_id, path, filename, content_type, stream, request_id, *, plan=None):
    from finance_multiagent.infrastructure.persistence.workspace_lock import workspace_lock
    workspace = owned_workspace(session, current_user(session), workspace_id)
    with workspace_lock(workspace.id):
        _recover_core_calls(session, workspace)
        return _upload_file(session, workspace_id, path, filename, content_type, stream, request_id, plan=plan)


def _recover_core_calls(session, workspace):
    from finance_multiagent.application.workspaces.tools import CoreContext
    from finance_multiagent.application.workspaces.materials import project
    from finance_multiagent.application.workspaces.tool_execution import _pending
    context = CoreContext(workspace.id, "file-api", lambda _: None)
    fs, private, _ = project(session, context)
    _pending(session, context, "", fs, private)


def _upload_file(session: Session, workspace_id, path, filename, content_type, stream, request_id, *, plan=None):
    user = current_user(session)
    workspace = owned_workspace(session, user, workspace_id, for_update=True)
    if workspace.status != "active":
        raise DomainError("conflict", "已归档工作区不能上传文件")
    try:
        mime, _ = allowed_upload(filename, content_type)
        relative = normalize_relpath(path, filename)
    except ValueError as error:
        if str(error) == "unsupported":
            raise DomainError("unsupported_media_type", "不支持的文件类型") from error
        raise DomainError("invalid_argument", "文件路径无效") from error
    if session.scalar(select(File.id).where(
            File.workspace_id == workspace.id, File.path == relative, File.removed_at.is_(None))):
        raise DomainError("conflict", "活动目录中该路径已有文件")
    try:
        if stream.seek(0, 2) > MAX_BYTES:
            raise DomainError("payload_too_large", "单个文件不能超过 200 MB")
        stream.seek(0)
        preview = preview_prefix(mime, stream)
    except (AttributeError, OSError) as error:
        raise DomainError("internal_error", "附件无法读取") from error
    ident = new_uuid()
    policy = policy_from_env()
    root = fs_root(workspace, policy)
    from finance_multiagent.infrastructure.filesystem.files import ProjectFiles
    from finance_multiagent.infrastructure.filesystem.files import project_write
    visible = ProjectFiles(workspace.root_path or root).path(relative)
    if visible.exists():
        raise DomainError("conflict", "工作区目录中该路径已有文件")
    uri = str(STORE.uri_for(root, ident))
    if workspace.root_path:
        from finance_multiagent.infrastructure.filesystem.uploads import checked_upload_path
        checked_upload_path(uri, ident, workspace.id, policy)
    try:
        digest, size = STORE.write_stream(root, ident, stream)
        project_write(visible, Path(uri).read_bytes())
    except ValueError as error:
        Path(uri).unlink(missing_ok=True)
        if str(error) == "payload_too_large":
            raise DomainError("payload_too_large", "单个文件不能超过 200 MB") from error
        raise DomainError("internal_error", "附件无法写入工作区") from error
    except OSError as error:
        Path(uri).unlink(missing_ok=True)
        raise DomainError("internal_error", "附件无法写入工作区") from error
    try:
        stamp = now()
        row = File(
            id=ident, workspace_id=workspace.id, path=relative, name=Path(relative).name, mime=mime,
            size_bytes=size, sha256=digest, origin="upload", readonly=False,
            preview_text=None if preview is None else preview[0], storage_uri=uri,
            uploaded_by=encode_id("us", user.id), created_at=stamp, removed_at=None,
        )
        session.add(row)
        workspace.last_activity_at = stamp
        workspace.updated_at = stamp
        record(session, workspace_id=workspace.id, actor=user, action="file.upload", target_type="file",
               target_id=ident, detail={"path": relative, "sha256": digest, "name": row.name}, request_id=request_id)
        if plan is not None:
            from finance_multiagent.application.workspaces.knowledge import attach
            attach(session, plan, encode_id("file", row.id), expected=digest)
        session.commit()
    except Exception as error:
        session.rollback()
        Path(uri).unlink(missing_ok=True)
        visible.unlink(missing_ok=True)
        diag = getattr(error.orig, "diag", None) if isinstance(error, IntegrityError) else None
        if getattr(diag, "constraint_name", None) == "uq_files_ws_path":
            raise DomainError("conflict", "活动目录中该路径已有文件") from error
        raise
    session.refresh(row)
    return file_body(row)


def get_file(session: Session, public_id):
    user = current_user(session)
    return file_body(_file_row(session, user, public_id))


def preview_file(session: Session, public_id):
    user = current_user(session)
    row = _file_row(session, user, public_id)
    from finance_multiagent.application.provenance.evidence import require_receipts
    from finance_multiagent.application.provenance.evidence import source_receipts
    require_receipts(session, source_receipts(session, [public_id], row.workspace_id))
    if row.preview_text is None:
        raise DomainError("preview_unavailable", "该文件类型不支持文本预览")
    with Path(row.storage_uri).open("rb") as stream:
        result = preview_prefix(row.mime, stream)
    truncated = bool(result and result[1])
    return {"file_id": encode_id("file", row.id), "preview_text": row.preview_text, "truncated": truncated}


def file_bytes(session: Session, public_id):
    user = current_user(session)
    row = _file_row(session, user, public_id)
    from finance_multiagent.application.provenance.evidence import require_receipts
    from finance_multiagent.application.provenance.evidence import source_receipts
    require_receipts(session, source_receipts(session, [public_id], row.workspace_id))
    payload = STORE.read(row.storage_uri)
    if row.sha256 and hashlib.sha256(payload).hexdigest() != row.sha256:
        raise DomainError("internal_error", "文件内容与记录的哈希不一致")
    return row, payload


def remove_file(session: Session, public_id, confirmed, request_id):
    from finance_multiagent.infrastructure.persistence.workspace_lock import workspace_lock
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    row = _file_row(session, current_user(session), public_id)
    with workspace_lock(row.workspace_id):
        _recover_core_calls(session, session.get(Workspace, row.workspace_id))
        return _remove_file(session, public_id, confirmed, request_id)


def _remove_file(session: Session, public_id, confirmed, request_id):
    if confirmed != "true":
        raise DomainError("invalid_argument", "移除附件需要确认")
    user = current_user(session)
    row = _file_row(session, user, public_id)
    if row.removed_at is not None:
        return
    from finance_multiagent.application.workspaces.knowledge_cleanup import impact
    if impact(session,session.get(File,row.id,with_for_update=True,populate_existing=True))["blocked"]:
        raise DomainError("evidence_dependency","附件仍是研究或对话的保留材料")
    stamp = now()
    row.removed_at = stamp
    record(session, workspace_id=row.workspace_id, actor=user, action="file.remove", target_type="file",
           target_id=row.id, detail={"path": row.path, "sha256": row.sha256, "name": row.name},
           request_id=request_id)
    session.commit()
