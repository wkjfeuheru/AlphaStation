"""Research identity and resource authorization in the current transaction."""

def initiator(budget, checkpoint_thread):
    user_id = checkpoint_thread
    if budget is not None:
        from finance_multiagent.infrastructure.persistence.session import session_factory
        from finance_multiagent.infrastructure.persistence.models.models import Workspace
        from finance_multiagent.infrastructure.persistence.models.models import Plan
        from finance_multiagent.infrastructure.persistence.models.models import Turn
        with session_factory()() as session:
            workspace = session.get(Workspace, budget.workspace_id)
            plan = session.get(Plan, budget.plan_id) if budget.plan_id else None
            turn = session.get(Turn, budget.turn_id) if budget.turn_id else None
            source = plan.root_spec if plan else ((turn.input_json or {}) if turn else {})
            user_id = str((source or {}).get("initiator_id") or (workspace.owner_id if workspace else checkpoint_thread))
    return user_id


from ...harness.runtime.ownership import ROOT_OWNER, TASK_OWNER

def permission(profile, catalog, ctx, spec, args):
    name = {"task": "agent_dispatch", "task_wait": "agent_wait"}.get(spec.name, spec.name)
    owner = TASK_OWNER.get() or ROOT_OWNER.get()
    if owner:
        from finance_multiagent.infrastructure.persistence.session import session_factory
        from finance_multiagent.application.research.agent_tools import permitted
        with session_factory()() as session:
            if TASK_OWNER.get():
                from finance_multiagent.application.research.branches import guard
                plan, _, _ = guard(session, owner)
            else:
                from finance_multiagent.application.research.root_state import guard
                plan, _ = guard(session, owner)
            if not permitted(plan, spec.name) or not permitted(plan, name):
                return "deny"
            from fnmatch import fnmatchcase
            if any(fnmatchcase(spec.name, pattern) or fnmatchcase(name, pattern)
                   for pattern in plan.root_spec["tool_grant"].get("ask", [])):
                return "ask"
    if name == "execute_code":
        return "allow" if profile is not None and profile.ptc else "deny"
    if name == "update_local_plan":
        return "allow" if ctx.run.depth == 1 else "deny"
    from ...harness.tools.registry import model_name
    return "allow" if name in {"tool_search", "tool_load"} or model_name(name) in catalog.entries() else "deny"

