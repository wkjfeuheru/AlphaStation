"""Resolve authorized storage for historical workspace memory."""
from pathlib import Path
from finance_multiagent.shared.errors import DomainError

def workspace_root(session, workspace_id):
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.application.workspaces.roots import default_volume_path
    from finance_multiagent.application.workspaces.service import policy_from_env

    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise DomainError("not_found", "工作区不存在")
    private = Path(default_volume_path(policy_from_env(), workspace.id))
    if workspace.root_path:
        # Legacy bindings still read their original memory and scratchpads.
        return str(private / "bound-memory") if workspace.bound_memory_private else workspace.root_path
    return str(private)

