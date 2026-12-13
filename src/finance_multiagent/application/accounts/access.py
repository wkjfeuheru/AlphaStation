from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.workspaces.roots import default_volume_path
from finance_multiagent.application.workspaces.roots import occupied_bind_paths


def current_user(session: Session) -> User:
    from finance_multiagent.application.accounts.auth import account_mode
    from finance_multiagent.application.accounts.auth import actor_id
    ident = actor_id.get()
    if account_mode() and ident is None:
        raise DomainError("unauthenticated", "请登录")
    user = session.get(User, ident or LOCAL_USER_ID)
    if user is None:
        raise DomainError("internal_error", "本地用户未初始化")
    return user


def network_admin(user):
    return user.id != LOCAL_USER_ID and user.role == "admin"


def can_access_workspace(user, workspace):
    return workspace.owner_id == user.id or network_admin(user)


def workspace_scope(user):
    from sqlalchemy import true
    return true() if network_admin(user) else Workspace.owner_id == user.id


def parse_id(kind, public, message="对象不存在"):
    try:
        return decode_id(kind, public)
    except (ValueError, AttributeError):
        raise DomainError("not_found", message) from None


def owned_workspace(session: Session, user: User, public_id: str, *, for_update=False) -> Workspace:
    row = session.get(Workspace, parse_id("ws", public_id, "工作区不存在"),
                      with_for_update=True if for_update else None, populate_existing=for_update)
    if row is None or not can_access_workspace(user, row):
        raise DomainError("not_found", "工作区不存在")
    return row


def counts(session: Session, workspace_id):
    def total(model):
        stmt = select(func.count()).select_from(model).where(model.workspace_id == workspace_id)
        if model is File:
            stmt = stmt.where(File.removed_at.is_(None))
        return int(session.scalar(stmt) or 0)
    return {
        "threads": total(Thread), "plans": total(Plan), "files": total(File), "artifacts": total(Artifact),
    }


def can_change_root(session: Session, workspace_id) -> bool:
    busy = session.scalar(select(func.count()).select_from(Thread).where(Thread.workspace_id == workspace_id))
    artifacts = session.scalar(select(func.count()).select_from(Artifact).where(Artifact.workspace_id == workspace_id))
    return int(busy or 0) == 0 and int(artifacts or 0) == 0


def occupied_roots(session: Session, policy, skip=None):
    roots = select(Workspace.id, Workspace.root_path)
    files = select(File.storage_uri)
    if skip is not None:
        roots = roots.where(Workspace.id != skip)
        files = files.where(File.workspace_id != skip)
    current = [path or default_volume_path(policy, ident) for ident, path in session.execute(roots)]
    return occupied_bind_paths(current, session.scalars(files))


def fs_root(workspace, policy):
    if workspace.root_path:
        return str(Path(workspace.root_path) / (".fma-" + str(workspace.id)))
    return default_volume_path(policy, workspace.id)


def owned_plan(session, plan_id, lock=False):
    from finance_multiagent.application.research import plans
    from finance_multiagent.shared.errors import require
    from finance_multiagent.shared.ids import encode_id

    ident = parse_id("pl", plan_id)
    p = plans.locked(session, ident) if lock else session.get(Plan, ident)
    require(p, "not_found", "计划不存在")
    owned_workspace(session, current_user(session), encode_id("ws", p.workspace_id))
    return p
