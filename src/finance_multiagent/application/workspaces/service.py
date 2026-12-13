from finance_multiagent.application.accounts.access import workspace_scope
import logging
import os
import shutil
from functools import wraps
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finance_multiagent.application.workspaces.views import workspace_body
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.workspaces import is_workspace_name_conflict
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import can_change_root
from finance_multiagent.application.accounts.access import counts
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import occupied_roots
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.infrastructure.persistence.workspace_paging import pinned_activity_keyset
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed
from finance_multiagent.application.workspaces.roots import RootPolicy
from finance_multiagent.application.workspaces.roots import default_volume_path
from finance_multiagent.application.workspaces.roots import validate_bind_root

LOG = logging.getLogger(__name__)

# FK-safe order: children with RESTRICT first, then parents. High-write tables have no FK
# but are keyed by workspace_id and must go with the workspace.
WORKSPACE_ROW_DELETES = (
    "DELETE FROM tool_approvals WHERE workspace_id = :id",
    "DELETE FROM workspace_tool_files WHERE workspace_id = :id",
    "DELETE FROM workspace_tool_calls WHERE workspace_id = :id",
    "DELETE FROM approvals WHERE workspace_id = :id",
    "DELETE FROM artifacts WHERE workspace_id = :id",
    "DELETE FROM files WHERE workspace_id = :id",
    "DELETE FROM model_budget_reservations WHERE scope IN (SELECT CAST(id AS text) FROM jobs WHERE workspace_id = :id)",
    "DELETE FROM jobs WHERE workspace_id = :id",
    """DELETE FROM model_budget_reservations
       WHERE task_run_id IN (SELECT id FROM task_runs WHERE workspace_id = :id)
          OR scope IN (SELECT CAST(id AS text) FROM turns WHERE workspace_id = :id)
          OR scope IN (SELECT CAST(id AS text) FROM plans WHERE workspace_id = :id)""",
    "DELETE FROM task_runs WHERE workspace_id = :id",
    "DELETE FROM task_dependencies WHERE plan_id IN (SELECT id FROM plans WHERE workspace_id = :id)",
    "DELETE FROM tasks WHERE workspace_id = :id",
    "DELETE FROM turns WHERE workspace_id = :id",
    "DELETE FROM turn_events WHERE workspace_id = :id",
    "DELETE FROM plan_events WHERE workspace_id = :id",
    "DELETE FROM plans WHERE workspace_id = :id",
    "DELETE FROM threads WHERE workspace_id = :id",
    "DELETE FROM provenance_records WHERE workspace_id = :id",
    "DELETE FROM cost_ledger WHERE workspace_id = :id",
)


def policy_from_env():
    roots = tuple(item.strip() for item in os.getenv("WORKSPACE_BIND_ROOTS", "").split(",") if item.strip())
    return RootPolicy(os.getenv("WORKSPACE_DATA_ROOT", "/workspaces"), roots)


def serialized_workspace_action(action):
    @wraps(action)
    def invoke(session, public_id, *args, **kwargs):
        from finance_multiagent.infrastructure.persistence.workspace_lock import workspace_lock
        workspace = owned_workspace(session, current_user(session), public_id)
        with workspace_lock(workspace.id):
            return action(session, public_id, *args, **kwargs)
    return invoke


def _limit(raw):
    try:
        value = int(50 if raw is None else raw)
    except (TypeError, ValueError):
        raise DomainError("invalid_argument", "分页参数无效") from None
    if value < 1 or value > 200:
        raise DomainError("invalid_argument", "分页参数无效")
    return value


def _touch(row):
    stamp = now()
    row.last_activity_at = stamp
    row.updated_at = stamp
    row.version += 1
    return stamp


def raise_name_conflict(error):
    if is_workspace_name_conflict(error):
        raise DomainError("conflict", "已存在同名工作区") from error
    raise error


def _commit_named_workspace(session, **audit):
    # Enqueuing the audit event can flush the name constraint before commit.
    try:
        record(session, **audit)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise_name_conflict(error)


def _unique_name(session, name, skip=None):
    stmt = select(Workspace.id).where(Workspace.name == name)
    if skip is not None:
        stmt = stmt.where(Workspace.id != skip)
    if session.scalar(stmt):
        raise DomainError("conflict", "已存在同名工作区")


def _bind(session, path, policy, skip=None):
    # Ancestors and descendants can conflict even when their strings differ.
    # Hold one root-claim lock through commit; scan the latest committed claims after acquiring it.
    session.execute(text("SELECT pg_advisory_xact_lock(782512002)"))
    return validate_bind_root(path, policy=policy, occupied=occupied_roots(session, policy, skip=skip))


def present(session, row, owner):
    if owner.id != row.owner_id:
        owner = session.get(User, row.owner_id)
    totals = counts(session, row.id)
    return workspace_body(row, owner, totals, not (totals["threads"] or totals["artifacts"]))


def list_workspaces(session: Session, *, status, q, pinned, cursor, limit):
    user = current_user(session)
    status = status or "active"
    if status not in {"active", "archived"}:
        raise DomainError("invalid_argument", "status 仅支持 active 或 archived")
    limit = _limit(limit)
    stmt = select(Workspace).where(workspace_scope(user), Workspace.status == status)
    if pinned is True:
        stmt = stmt.where(Workspace.pinned.is_(True))
    if q:
        if len(q) < 2:
            raise DomainError("invalid_argument", "搜索词至少 2 个字符")
        stmt = stmt.where(Workspace.name.ilike(f"%{q}%"))
    if cursor:
        parts = decode_cursor(cursor, 3)
        pin, activity, ident = typed(parts[0], "bool"), typed(parts[1], "dt"), typed(parts[2], "uuid")
        stmt = stmt.where(pinned_activity_keyset(pin, activity, ident))
    counters = {}
    for key, model in (("threads", Thread), ("plans", Plan), ("artifacts", Artifact), ("files", File)):
        counter = select(func.count()).select_from(model).where(model.workspace_id == Workspace.id)
        if model is File:
            counter = counter.where(File.removed_at.is_(None))
        counters[key] = counter.correlate(Workspace).scalar_subquery().label(key)
    stmt = stmt.join(User, User.id == Workspace.owner_id).add_columns(User, *counters.values())
    found = session.execute(stmt.order_by(Workspace.pinned.desc(), Workspace.last_activity_at.desc(),
                                           Workspace.id.desc()).limit(limit + 1)).all()
    _, next_cursor = slice_page([r[0] for r in found], limit, ("pinned", "last_activity_at", "id"))
    items = []
    for workspace, owner, *values in found[:limit]:
        totals = dict(zip(counters, values, strict=True))
        items.append(workspace_body(workspace, owner, totals, not (totals["threads"] or totals["artifacts"])))
    return items, next_cursor


def create_workspace(session: Session, payload, request_id):
    user = current_user(session)
    name = (payload.get("name") or "").strip()
    if not name or len(name) > 80:
        raise DomainError("invalid_argument", "工作区名称须为 1–80 个字符")
    _unique_name(session, name)
    policy = policy_from_env()
    ident = new_uuid()
    root_path = payload.get("root_path")
    if root_path:
        root_path = _bind(session, root_path, policy)
    else:
        Path(default_volume_path(policy, ident)).mkdir(parents=True, exist_ok=True)
        root_path = None
    stamp = now()
    row = Workspace(
        id=ident, name=name, goal=(payload.get("goal") or None), tickers=[],
        owner_id=user.id, status="active", pinned=False, last_activity_at=stamp,
        created_at=stamp, updated_at=stamp, version=1, root_path=root_path, bound_memory_private=bool(root_path),
    )
    session.add(row)
    _commit_named_workspace(session, workspace_id=ident, actor=user, action="workspace.create", target_type="workspace",
           target_id=ident, detail={"name": name, "root_status": "bound" if root_path else "unbound"},
           request_id=request_id)
    session.refresh(row)
    return present(session, row, user)


def get_workspace(session: Session, public_id):
    user = current_user(session)
    return present(session, owned_workspace(session, user, public_id), user)


@serialized_workspace_action
def patch_workspace(session: Session, public_id, payload, match, request_id):
    user = current_user(session)
    row = owned_workspace(session, user, public_id, for_update=True)
    _require_match(row, match)
    if "name" in payload:
        name = (payload.get("name") or "").strip()
        if not name or len(name) > 80:
            raise DomainError("invalid_argument", "工作区名称须为 1–80 个字符")
        _unique_name(session, name, skip=row.id)
        row.name = name
    if "goal" in payload:
        row.goal = payload.get("goal")
    if "pinned" in payload:
        if not isinstance(payload.get("pinned"), bool):
            raise DomainError("validation_failed", "pinned 须为布尔值")
        row.pinned = payload["pinned"]
    warn, limit = row.turn_warn_cny, row.turn_limit_cny
    if "turn_warn_cny" in payload:
        warn = _money(payload["turn_warn_cny"])
    if "turn_limit_cny" in payload:
        limit = _money(payload["turn_limit_cny"])
    if "turn_warn_cny" in payload or "turn_limit_cny" in payload:
        if warn < 0 or limit <= 0 or warn > limit:
            raise DomainError("validation_failed", "须满足 0 ≤ 告警阈值 ≤ 硬停阈值，且硬停大于 0")
        row.turn_warn_cny, row.turn_limit_cny = warn, limit
    _touch(row)
    _commit_named_workspace(session, workspace_id=row.id, actor=user, action="workspace.update", target_type="workspace",
           target_id=row.id, detail={"fields": sorted(payload)}, request_id=request_id)
    session.refresh(row)
    return present(session, row, user)


@serialized_workspace_action
def archive_workspace(session: Session, public_id, request_id):
    user = current_user(session)
    row = owned_workspace(session, user, public_id, for_update=True)
    if row.status == "archived":
        raise DomainError("conflict", "工作区已归档")
    stamp = _touch(row)
    row.status = "archived"
    row.archived_at = stamp
    record(session, workspace_id=row.id, actor=user, action="workspace.archive", target_type="workspace",
           target_id=row.id, detail={"name": row.name}, request_id=request_id)
    session.commit()
    session.refresh(row)
    return present(session, row, user)


@serialized_workspace_action
def restore_workspace(session: Session, public_id, request_id):
    user = current_user(session)
    row = owned_workspace(session, user, public_id, for_update=True)
    if row.status != "archived":
        return present(session, row, user)
    _touch(row)
    row.status = "active"
    row.archived_at = None
    record(session, workspace_id=row.id, actor=user, action="workspace.restore", target_type="workspace",
           target_id=row.id, detail={"name": row.name}, request_id=request_id)
    session.commit()
    session.refresh(row)
    return present(session, row, user)


def collect_workspace_purge(session: Session, workspace_id):
    def column(model, attr):
        return list(session.scalars(select(getattr(model, attr)).where(model.workspace_id == workspace_id)).all())

    files = list(session.execute(select(File.id, File.storage_uri, File.sha256, File.origin).where(
        File.workspace_id == workspace_id, File.storage_uri.is_not(None))))
    return {
        "file_uris": [uri for _, uri, _, _ in files],
        "uploads": [(ident, uri, sha) for ident, uri, sha, origin in files if origin == "upload"],
        "artifact_uris": [uri for uri in column(Artifact, "storage_uri") if uri],
        "thread_ids": column(Thread, "id"),
        "turn_ids": column(Turn, "id"),
        "plan_ids": column(Plan, "id"),
        "task_ids": column(Task, "id"),
        "run_ids": column(TaskRun, "id"),
    }


def purge_workspace_rows(session: Session, workspace_id):
    for statement in WORKSPACE_ROW_DELETES:
        session.execute(text(statement), {"id": workspace_id})


def _object_key(uri, bucket):
    prefix = "s3://" + bucket + "/"
    text_uri = str(uri)
    if text_uri.startswith(prefix):
        return text_uri[len(prefix):]
    return None


def purge_object_store(workspace_id, uris=(), *, store=None, bucket=None):
    if store is None:
        from finance_multiagent.infrastructure.storage.objects import bucket_name
        from finance_multiagent.infrastructure.storage.objects import object_store
        store = object_store()
        bucket = bucket or bucket_name()
    prefixes = [
        f"artifacts/{workspace_id.hex}/",
        f"report-renders/{workspace_id.hex}/",
        f"provenance/{workspace_id.hex}/",
    ]
    keys = {_object_key(uri, bucket) for uri in uris}
    for prefix, exact in [(p, False) for p in prefixes] + [(k, True) for k in keys if k]:
        try:
            items = store.list_objects(bucket, prefix=prefix, recursive=True, include_version=True)
        except TypeError:
            items = store.list_objects(bucket, prefix=prefix, recursive=True)
        for obj in items:
            if exact and obj.object_name != prefix:
                continue
            kwargs = {}
            version = getattr(obj, "version_id", None)
            if version:
                kwargs["version_id"] = version
            store.remove_object(bucket, obj.object_name, **kwargs)


def purge_checkpoints(thread_ids, run_ids, plan_ids=(), task_ids=()):
    keys = [f"chat:{item}" for item in thread_ids] + [f"task:{item}" for item in run_ids]
    prefixes = [f"chat:{item}:%" for item in thread_ids] + [f"plan:{item}:%" for item in plan_ids]
    prefixes += [f"subagent:{item}:v%" for item in task_ids]
    if not keys and not prefixes:
        return
    import psycopg
    from finance_multiagent.infrastructure.storage.secrets import postgres_dsn

    with psycopg.connect(postgres_dsn(), connect_timeout=2) as connection:
        connection.execute("DELETE FROM agent_checkpoints WHERE namespace = ANY(%s) OR namespace LIKE ANY(%s)",
                           (keys, prefixes))
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            if connection.execute("SELECT to_regclass(%s)", (f"langgraph.{table}",)).fetchone()[0]:
                connection.execute(
                    f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(%s) OR thread_id LIKE ANY(%s)",
                    (keys, prefixes),
                )


def purge_files(workspace_id, uploads, policy):
    from finance_multiagent.infrastructure.filesystem.uploads import checked_upload_path
    from finance_multiagent.infrastructure.filesystem.uploads import verify_upload

    for file_id, uri, checksum in uploads:
        path = checked_upload_path(uri, file_id, workspace_id, policy)
        if path.exists():
            verify_upload(path, checksum)
            path.unlink()
    expected = Path(default_volume_path(policy, workspace_id))
    resolved = expected.resolve()
    if resolved != expected.absolute() or resolved.parent != Path(policy.data_root).resolve():
        raise DomainError("input_fingerprint_mismatch", "工作区卷的路径已变化")
    if resolved.exists():
        shutil.rmtree(resolved)


@serialized_workspace_action
def delete_workspace(session: Session, public_id, request_id):
    user = current_user(session)
    row = owned_workspace(session, user, public_id, for_update=True)
    if row.status != "archived":
        raise DomainError("conflict", "仅已归档工作区可以删除")
    from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
    if session.scalar(select(ResultVersion.id).where(ResultVersion.workspace_id == row.id).limit(1)) is not None:
        raise DomainError("evidence_dependency", "工作区含保留中的研究成果和交付记录")
    from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
    from finance_multiagent.infrastructure.persistence.models.knowledge import ContextSnapshot
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    from finance_multiagent.infrastructure.persistence.models.knowledge import FileBinding
    from finance_multiagent.infrastructure.persistence.models.knowledge import KnowledgeAsset
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    for model in (CleanupJob,ContextSnapshot,EvidenceItem,FileBinding,KnowledgeAsset,MemoryHead,MemoryJob,SourcePolicy):
        if session.scalar(select(model.workspace_id).where(model.workspace_id==row.id).limit(1)) is not None:
            raise DomainError("evidence_dependency","工作区有研究证据、记忆或待处理清理记录，需要先核验保留范围")
    snapshot = collect_workspace_purge(session, row.id)
    purge_workspace_rows(session, row.id)
    record(
        session, workspace_id=row.id, actor=user, action="workspace.delete",
        target_type="workspace", target_id=row.id,
        detail={
            "name": row.name,
            "threads": len(snapshot["thread_ids"]),
            "plans": len(snapshot["plan_ids"]),
            "files": len(snapshot["file_uris"]),
            "artifacts": len(snapshot["artifact_uris"]),
        },
        request_id=request_id,
    )
    from finance_multiagent.application.workspaces.cleanup import enqueue
    enqueue(session, row.id, "workspace_files", {"uploads": snapshot.get("uploads", [])})
    enqueue(session, row.id, "workspace_objects", {"uris": snapshot["artifact_uris"]})
    enqueue(session, row.id, "workspace_checkpoints", {"threads": snapshot["thread_ids"], "runs": snapshot["run_ids"],
            "plans": snapshot["plan_ids"], "tasks": snapshot["task_ids"]})
    session.delete(row)
    session.commit()


@serialized_workspace_action
def bind_root(session: Session, public_id, root_path, request_id):
    user = current_user(session)
    row = owned_workspace(session, user, public_id, for_update=True)
    if not can_change_root(session, row.id):
        raise DomainError("workspace_root_locked", "已产生会话或产物，不能更换根目录")
    if not root_path:
        raise DomainError("invalid_argument", "root_path 必填")
    policy = policy_from_env()
    bound = _bind(session, root_path, policy, skip=row.id)
    if row.root_path != bound:
        row.bound_memory_private = True
        row.root_path = bound
    _touch(row)
    record(session, workspace_id=row.id, actor=user, action="workspace.root.bind", target_type="workspace",
           target_id=row.id, detail={"root_path": row.root_path}, request_id=request_id)
    session.commit()
    session.refresh(row)
    return present(session, row, user)


def _require_match(row, match):
    if match is None:
        raise DomainError("invalid_argument", "写操作必须携带 If-Match")
    token = str(match).strip().strip('"')
    try:
        version = int(token)
    except ValueError:
        raise DomainError("invalid_argument", "If-Match 必须是版本号") from None
    if version != row.version:
        raise DomainError("stale_version", "资源已被更新，请刷新后重试", {"current_version": row.version})


def _money(raw):
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        raise DomainError("validation_failed", "金额格式无效") from None
    if not value.is_finite():
        raise DomainError("validation_failed", "金额格式无效")
    return value
