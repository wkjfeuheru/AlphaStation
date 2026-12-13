from finance_multiagent.harness.capabilities.budget.model import ModelBudget as CoreModelBudget
from datetime import timedelta
from decimal import Decimal
import os

from sqlalchemy import text

from finance_multiagent.application.runtime import require_tier
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.accounts.access import network_admin
from finance_multiagent.shared.clock import now


def reservation_ttl_hours():
    raw = os.getenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "24")
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise DomainError("internal_error", "预算预留 TTL 配置无效") from None






class ModelBudget(CoreModelBudget):
    def __init__(self, workspace_id, agent, **options):
        from finance_multiagent.application.runtime import dependencies
        super().__init__(workspace_id, agent, store=dependencies().model_budget_store(),
                         tier_config=lambda tier: require_tier(tier), **options)


def _warn(session, scope, workspace, total):
        from finance_multiagent.infrastructure.events.streams import append_event
        from finance_multiagent.infrastructure.events.streams import lock_thread
        from finance_multiagent.shared.ids import encode_id
        from finance_multiagent.application.operations.notifications import notify

        root = "#/workspace/" + encode_id("ws", workspace.id)
        turn = session.get(Turn, scope.turn_id) if scope.turn_id else None
        if not turn:
            notify(session, workspace.owner_id, "warn", "研究预算已达预警线", None, root)
            return None
        lock_thread(session, turn.thread_id)
        event = append_event(session, workspace_id=workspace.id, thread_id=turn.thread_id, turn_id=turn.id,
                             event_type="budget.warning", fields={
                                 "scope": "turn", "used": str(total), "limit": str(workspace.turn_limit_cny),
                                 "agent": scope.agent,
                             })
        notify(session, workspace.owner_id, "warn", "研究预算已达预警线", None,
               root + "?thread=" + encode_id("th", turn.thread_id))
        return turn.thread_id, event

def release_unknown(session):
    ttl = reservation_ttl_hours()
    if ttl <= 0:
        return 0
    result = session.execute(
        text("""DELETE FROM model_budget_reservations r WHERE r.usage_unknown AND r.plan_run_id IS NULL
             AND r.created_at < :cutoff AND NOT EXISTS
             (SELECT 1 FROM subagent_instances i WHERE i.task_run_id = r.task_run_id)"""),
        {"cutoff": now() - timedelta(hours=ttl)},
    )
    return result.rowcount or 0


def unknown_summary(session, user):
    ttl = reservation_ttl_hours()
    params = {"uid": user.id}
    query = """
        SELECT count(*), coalesce(sum(r.cost_cny), 0)
        FROM model_budget_reservations r
        LEFT JOIN task_runs tr ON tr.id = r.task_run_id
        LEFT JOIN turns t ON r.task_run_id IS NULL AND r.scope = t.id::text
        LEFT JOIN plans p ON r.task_run_id IS NULL AND r.scope = p.id::text
        LEFT JOIN jobs j ON r.task_run_id IS NULL AND r.scope = j.id::text
        LEFT JOIN workspaces ws ON ws.id = coalesce(tr.workspace_id, t.workspace_id, p.workspace_id, j.workspace_id)
        WHERE r.usage_unknown = true
    """
    if not network_admin(user):
        query += " AND ws.owner_id = :uid"
    if ttl > 0:
        query += " AND r.created_at >= :cutoff"
        params["cutoff"] = now() - timedelta(hours=ttl)
    count, cost = session.execute(text(query), params).one()
    return {"count": int(count or 0), "cost_cny": cost or Decimal(0), "ttl_hours": ttl}



from finance_multiagent.harness.capabilities.budget.policy import assess_budget

from finance_multiagent.harness.capabilities.budget.policy import ledger_cost

from finance_multiagent.harness.capabilities.budget.service import UsageCallback


def model_authority(session, scope):
    if scope.task_identity:
        from finance_multiagent.application.research.agent_tools import task_scope
        plan, *_ = task_scope(session, scope.task_identity)
    else:
        from finance_multiagent.application.research.root_state import guard
        plan, _ = guard(session, scope.root_identity)
    return plan
