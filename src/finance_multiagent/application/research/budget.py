"""Research-wide accounting; every mutation is serialized by its Plan row."""
from decimal import Decimal
import json
import os
from sqlalchemy import select
from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.clock import now

DIMENSIONS = {'tokens', 'cost_cny', 'tool_calls', 'execution_ms', 'recoveries'}


def research_type(objective):
    import re
    if re.search(r"深度研究|研究报告|研报|投资论证|竞争格局",objective):
        return "deep_research"
    if re.search(r"计算|回测|建模|对比|估算",objective):
        return "calculation"
    if re.search(r"查询|查一下|最新股价|什么是|解释",objective):
        return "simple_query"
    return "default"


def configured_policy(workspace, research_type="default"):
    """No guessed production caps: missing dimensions remain pending configuration."""
    raw = os.getenv('FMA_RESEARCH_BUDGET_CONFIG', '')
    try:
        policy = json.loads(raw) if raw else {}
        if isinstance(policy, dict) and "profiles" in policy:
            profiles = policy["profiles"]
            if not isinstance(profiles, dict) or set(policy) - {"defaults","profiles"}:
                raise ValueError("profiles")
            policy = {**policy.get("defaults", {}), **profiles.get(research_type,{})}
        if not isinstance(policy, dict) or set(policy) - DIMENSIONS:
            raise ValueError('dimensions')
        if any(not isinstance(v, dict) or set(v) - {'limit', 'reserve'} for v in policy.values()):
            raise ValueError('fields')
    except (ValueError, TypeError):
        raise DomainError('budget_unconfigured', '研究预算配置不是有效的维度配置对象') from None
    defaults = {name: {'limit': str(workspace.turn_limit_cny) if name == 'cost_cny' else None,
                       'reserve': 0} for name in DIMENSIONS}
    defaults.update(policy)
    for name, values in defaults.items():
        limit, _ = amounts(values)
        cap = (getattr(workspace,"budget_caps",None) or {}).get(name)
        if cap is not None and limit is not None and limit > Decimal(str(cap)):
            raise DomainError("budget_unconfigured","研究预算配置超过工作区上限")
    return defaults




















def pending_extension(session, plan, details=None):
    from uuid import UUID
    from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
    from finance_multiagent.shared.ids import new_uuid
    actor = (plan.root_spec or {}).get("initiator_id")
    if not actor:
        return
    exists = session.scalar(select(PendingAction.id).where(PendingAction.plan_id == plan.id,
                            PendingAction.kind == "extend_budget", PendingAction.status == "pending"))
    proposed = (details or {}).get("requested_increase") or {}
    if exists and proposed:
        row = session.get(PendingAction,exists)
        proposal = {**row.detail.get("requested_increase",{}), **proposed}
        if proposal != row.detail.get("requested_increase"):
            row.detail = {**row.detail,"requested_increase":proposal}
            row.version += 1
    if not exists:
        from finance_multiagent.application.research.root_state import emit
        from finance_multiagent.shared.ids import encode_id
        row = PendingAction(id=new_uuid(), plan_id=plan.id, user_id=UUID(actor), kind="extend_budget",
                            status="pending", version=1, detail={"available_actions":["extend_budget"], "requested_increase":proposed,
                            "continuation_scope":plan.title}, created_at=now())
        session.add(row)
        session.flush()
        emit(session, plan.id, "delivery.action_required", {"action_id":encode_id("pa",row.id),"kind":row.kind})


def snapshot(session, plan):
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.shared.serialization import digest
    rows = session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == plan.id))
    accounts = {a.dimension: {"limit":str(a.limit_amount) if a.limit_amount is not None else None,
                "spent":str(a.spent), "held":str(a.held), "reserve":str(a.closure_reserve), "version":a.version}
                for a in rows}
    caps = session.get(Workspace, plan.workspace_id).budget_caps
    return {"accounts":accounts, "caps":caps, "budget_version":digest([accounts, caps]),
            "profile":(plan.orchestration or {}).get("budget_policy",{})}




def extend(session, plan, increments, expected):
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.shared.errors import require
    ws = session.get(Workspace, plan.workspace_id, with_for_update=True, populate_existing=True)
    require(snapshot(session, plan)["budget_version"] == expected, "stale_version", "预算版本已变化")
    updates = []
    for dim, delta in validate_amounts(increments).items():
        row = account(session, plan.id, dim)
        cap = ws.budget_caps.get(dim)
        require(row.limit_amount is not None and cap is not None and row.limit_amount + delta <= Decimal(str(cap)),
                "quota_exceeded", "该增量超过工作区已配置上限")
        updates.append((row, delta))
    for row, delta in updates:
        row.limit_amount += delta
        row.version += 1
    session.flush()

from finance_multiagent.harness.capabilities.budget.policy import amounts, validate_amounts

from finance_multiagent.infrastructure.persistence.execution_budget import _lock, ready, configure, account, hold, settle, record_elapsed, check_time
