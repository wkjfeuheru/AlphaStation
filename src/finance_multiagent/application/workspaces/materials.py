"""Authorization and publication of materials used by workspace core tools."""
import json
import mimetypes
from pathlib import Path

from sqlalchemy import select

from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolFile
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.application.accounts.access import fs_root
from finance_multiagent.application.provenance import evidence
from finance_multiagent.infrastructure.filesystem.files import ProjectFiles
from finance_multiagent.infrastructure.filesystem.files import sha
from finance_multiagent.shared.paths import relative_path
from finance_multiagent.application.workspaces.service import policy_from_env


def project(session, context):
    execution = context.guard(session)
    workspace = session.get(Workspace, context.workspace_id, populate_existing=True)
    if not workspace or workspace.status != "active":
        raise DomainError("permission_denied", "工作区当前不可操作")
    managed = Path(fs_root(workspace, policy_from_env()))
    root = Path(workspace.root_path) if workspace.root_path else managed
    return ProjectFiles(root, journal_root=managed / ".fma-core" / "journals"), managed / ".fma-core", execution


def source_refs(session, context, execution):
    refs = set()
    if execution:
        plan, _, run = execution
        refs.update(encode_id("prv", ident) for ident in session.scalars(
            select(ProvenanceRecord.id).where(ProvenanceRecord.plan_id == plan.id)))
        refs.update(evidence.source_receipts(session, list(evidence.material_refs(run.resolved_inputs)), context.workspace_id))
    else:
        # A conversation can paraphrase earlier workspace material. Conservatively
        # preserve all receipts instead of losing provenance when text is rewritten.
        refs.update(encode_id("prv", ident) for ident in session.scalars(
            select(ProvenanceRecord.id).where(ProvenanceRecord.workspace_id == context.workspace_id)))
    return refs


def file_receipts(session, workspace_id, path=None):
    stmt = select(WorkspaceToolFile).where(WorkspaceToolFile.workspace_id == workspace_id)
    if path is not None:
        stmt = stmt.where(WorkspaceToolFile.path == relative_path(path))
    refs = {ref for row in session.scalars(stmt) for ref in row.provenance_ids}
    evidence.require_receipts(session, refs)
    return refs


def reference_bytes(session, context, execution, ref):
    """Authorize first, then load complete immutable bytes within the input limit."""
    from finance_multiagent.harness.ports.sandbox import INPUT_BYTES
    if context.owner and "task_id" in context.owner and execution[1].kind == "agent":
        from finance_multiagent.application.research.agent_tools import authorized_material
        kind, row = authorized_material(session, execution[0], execution[2], context.owner, ref)
    else:
        try:
            kind = ref.split("_", 1)[0]
            model = {"file": File, "art": Artifact, "prv": ProvenanceRecord, "ev": evidence.EvidenceItem}[kind]
            row = session.get(model, decode_id(kind, ref))
        except (KeyError, ValueError, AttributeError):
            raise DomainError("not_found", "Invalid material reference") from None
        if not row or row.workspace_id != context.workspace_id:
            raise DomainError("not_found", "Material is outside this workspace")
    evidence.require_receipts(session, evidence.source_receipts(session, [ref], context.workspace_id))
    if kind in {"file", "art"} and row.size_bytes > INPUT_BYTES:
        raise DomainError("payload_too_large", "Material exceeds the input limit")
    if kind == "file":
        from finance_multiagent.application.workspaces.tool_files import verified_stream
        with verified_stream(session, context.workspace_id, ref, row.sha256) as (_, stream):
            raw = stream.read(INPUT_BYTES + 1)
    elif kind == "art":
        from finance_multiagent.application.delivery.results.exports import artifact_access
        from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
        artifact_access(session, row)
        raw = read_artifact(row)
    elif kind == "ev":
        raw = json.dumps(evidence.read_item(session, row), ensure_ascii=False, allow_nan=False, default=str).encode()
    else:
        from finance_multiagent.application.sources.service import read_provenance_result
        raw = json.dumps(read_provenance_result(session, row), ensure_ascii=False, allow_nan=False, default=str).encode()
    if len(raw) > INPUT_BYTES:
        raise DomainError("payload_too_large", "Material exceeds the input limit")
    return raw, getattr(row, "mime", None) or "application/json"


def materialize_references(session, context, execution, refs):
    from finance_multiagent.harness.ports.sandbox import INPUT_BYTES
    frozen, remaining = {}, INPUT_BYTES
    for ref in dict.fromkeys(refs):
        raw, _ = reference_bytes(session, context, execution, ref)
        remaining -= len(raw)
        if remaining < 0:
            raise DomainError("payload_too_large", "Combined materials exceed the input limit")
        frozen[ref] = raw
    return frozen


def read_reference(session, context, execution, ref, offset=0, limit=12000):
    raw, mime = reference_bytes(session, context, execution, ref)
    result = {"ref": ref, "sha256": sha(raw), "mime": mime, "size_bytes": len(raw)}
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return {**result, "binary": True}
    end = min(offset + limit, len(text))
    return {**result, "text": text[offset:end], "offset": offset,
            "next_offset": end if end < len(text) else None, "truncated": end < len(text)}


def publish_files(session, context, execution, files, changes, receipts):
    from finance_multiagent.infrastructure.filesystem.uploads import FileStore
    from finance_multiagent.application.delivery.artifacts import write_artifact
    workspace = session.get(Workspace, context.workspace_id)
    managed = fs_root(workspace, policy_from_env())
    artifacts, file_ids = [], []
    for change in changes:
        path = change["path"]
        tracked = session.get(WorkspaceToolFile, (context.workspace_id, path))
        old = session.scalar(select(File).where(File.workspace_id == context.workspace_id,
                             File.path == path, File.removed_at.is_(None)))
        if old:
            # Keep the old immutable upload copy and ID for frozen references.
            old.removed_at = now()
            session.flush()
        if change["sha256"] is None:
            if tracked:
                session.delete(tracked)
            continue
        raw = files[path]
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        ref = None
        if execution:
            plan, task, run = execution
            ref = write_artifact(session, plan, task, run, "workspace/" + path, raw, kind="file", mime=mime)
            artifacts.append(ref)
        ident = new_uuid()
        file_ids.append(encode_id("file", ident))
        uri = FileStore().write(managed, ident, raw)
        session.add(File(id=ident, workspace_id=context.workspace_id, path=path, name=Path(path).name,
                         mime=mime, size_bytes=len(raw), sha256=sha(raw), origin="upload", readonly=False,
                         preview_text=raw[:8000].decode("utf-8", errors="replace") if mime.startswith("text/") else None,
                         storage_uri=uri, uploaded_by="agent", created_at=now(), removed_at=None))
        if tracked is None:
            tracked = WorkspaceToolFile(workspace_id=context.workspace_id, path=path)
            session.add(tracked)
        tracked.sha256, tracked.provenance_ids = sha(raw), sorted(receipts)
        tracked.artifact_refs, tracked.updated_at = [ref] if ref else [], now()
    return artifacts, file_ids
