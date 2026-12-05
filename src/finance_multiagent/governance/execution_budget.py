"""Research-wide accounting; every mutation is serialized by its Plan row."""
from decimal import Decimal, InvalidOperation
import json
import os
from sqlalchemy import select
from finance_multiagent.db.models import Plan
from finance_multiagent.db.execution import BudgetAccount, BudgetEntry
from ..core.domain import DomainError
from ..core.clock import now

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


def ready(session, plan_id):
    rows = list(session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == plan_id)))
    return len(rows) == len(DIMENSIONS) and all(row.limit_amount is not None for row in rows)


def _lock(session, plan_id):
    plan = session.get(Plan, plan_id, with_for_update=True, populate_existing=True)
    if not plan:
        raise DomainError('resource_not_found', '研究不存在')
    return plan


def amounts(values):
    try:
        limit = Decimal(str(values['limit'])) if values.get('limit') is not None else None
        reserve = Decimal(str(values.get('reserve', 0)))
    except InvalidOperation as exc:
        raise DomainError('invalid_argument', '预算额度必须为有效十进制数') from exc
    if not reserve.is_finite() or reserve < 0 or (limit is not None and
            (not limit.is_finite() or limit < reserve)):
        raise DomainError('invalid_argument', '预算配置无效')
    return limit, reserve


def configure(session, plan_id, config):
    plan = _lock(session, plan_id)
    for dimension, values in config.items():
        if dimension not in DIMENSIONS:
            raise DomainError('invalid_argument', '未知预算维度')
        limit, reserve = amounts(values)
        existing = session.get(BudgetAccount, (plan_id, dimension))
        if existing:
            if (existing.limit_amount is None and not existing.spent and not existing.held
                    and plan.execution_status == 'PENDING' and not plan.current_plan_run_id):
                existing.limit_amount, existing.closure_reserve = limit, reserve
                continue
            if existing.limit_amount != limit or existing.closure_reserve != reserve:
                raise DomainError('state_conflict', '预算变更须通过独立授权扩额流程')
            continue
        session.add(BudgetAccount(plan_id=plan_id, dimension=dimension, limit_amount=limit,
                                  closure_reserve=reserve, held=0, spent=0, version=1))
    session.flush()
    if ready(session, plan_id) and plan.execution_status == 'PENDING' and plan.active_since is None:
        plan.active_since = now()
        session.flush()


def account(session, plan_id, dimension):
    _lock(session, plan_id)
    row = session.get(BudgetAccount, (plan_id, dimension), populate_existing=True)
    if row is None:
        raise DomainError('budget_unconfigured', f'预算维度未登记：{dimension}')
    return row


def hold(session, plan_id, dimension, identity, amount, *, closure=False):
    row = account(session, plan_id, dimension)
    amount = Decimal(str(amount))
    if not amount.is_finite() or amount < 0:
        raise DomainError('invalid_argument', '预算保留量无效')
    previous = session.get(BudgetEntry, (plan_id, dimension, identity))
    if previous:
        if previous.held != amount or previous.closure != closure:
            raise DomainError('idempotency_conflict', '同一预算身份不能改变载荷')
        return previous
    available = row.limit_amount
    if available is not None:
        available -= 0 if closure else row.closure_reserve
        if row.spent + row.held + amount > available:
            raise DomainError('quota_exceeded', f'{dimension} 预算不足',
                              {"requested_increase":{dimension:str(row.spent + row.held + amount - available)}})
    entry = BudgetEntry(plan_id=plan_id, dimension=dimension, identity=identity, held=amount,
                        status='held', closure=closure, created_at=now())
    row.held += amount
    row.version += 1
    session.add(entry)
    session.flush()
    return entry


def settle(session, plan_id, dimension, identity, actual):
    row = account(session, plan_id, dimension)
    entry = session.get(BudgetEntry, (plan_id, dimension, identity))
    actual = Decimal(str(actual))
    if entry is None or not actual.is_finite() or actual < 0:
        raise DomainError('state_conflict', '预算结算缺少有效保留记录')
    if entry.status != 'held':
        if entry.amount != actual:
            raise DomainError('idempotency_conflict', '结算金额与既有回执不一致')
        return
    # Actual usage is never erased even if the supplier exceeds its estimate.
    row.held -= entry.held
    row.spent += actual
    row.version += 1
    entry.amount, entry.status = actual, 'settled' if actual else 'released'
    session.flush()


def record_elapsed(session, plan):
    if plan.active_since is None:
        return
    stamp = now()
    elapsed = max(0, int((stamp - plan.active_since).total_seconds() * 1000))
    identity = 'clock:' + plan.active_since.isoformat()
    row = account(session, plan.id, 'execution_ms')
    entry = session.get(BudgetEntry, (plan.id, 'execution_ms', identity))
    if entry is None:
        session.add(BudgetEntry(plan_id=plan.id, dimension='execution_ms', identity=identity,
                               held=0, amount=elapsed, status='settled', closure=False, created_at=stamp))
        row.spent += elapsed
        row.version += 1
        plan.active_ms += elapsed
    plan.active_since = None
    session.flush()


def check_time(session, plan):
    row = account(session, plan.id, 'execution_ms')
    active = max(0, int((now() - plan.active_since).total_seconds() * 1000)) if plan.active_since else 0
    if row.limit_amount is not None and row.spent + active >= row.limit_amount:
        raise DomainError('quota_exceeded', '研究执行时长预算已耗尽')


def pending_extension(session, plan, details=None):
    from uuid import UUID
    from finance_multiagent.db.delivery import PendingAction
    from ..core.ids import new_uuid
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
        from ..runtime.roots.root_execution import emit
        from ..core.ids import encode_id
        row = PendingAction(id=new_uuid(), plan_id=plan.id, user_id=UUID(actor), kind="extend_budget",
                            status="pending", version=1, detail={"available_actions":["extend_budget"], "requested_increase":proposed,
                            "continuation_scope":plan.title}, created_at=now())
        session.add(row)
        session.flush()
        emit(session, plan.id, "delivery.action_required", {"action_id":encode_id("pa",row.id),"kind":row.kind})


def snapshot(session, plan):
    from finance_multiagent.db.models import Workspace
    from ..runtime.tasks.task_graph import digest
    rows = session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == plan.id))
    accounts = {a.dimension: {"limit":str(a.limit_amount) if a.limit_amount is not None else None,
                "spent":str(a.spent), "held":str(a.held), "reserve":str(a.closure_reserve), "version":a.version}
                for a in rows}
    caps = session.get(Workspace, plan.workspace_id).budget_caps
    return {"accounts":accounts, "caps":caps, "budget_version":digest([accounts, caps]),
            "profile":(plan.orchestration or {}).get("budget_policy",{})}


def validate_amounts(values):
    if not values or values.keys() - DIMENSIONS:
        raise DomainError("invalid_argument", "请选择有效预算维度")
    result = {}
    for name, raw in values.items():
        value, _ = amounts({"limit":raw})
        if (value is None or value <= 0 or value >= 10**18 or value.as_tuple().exponent < -6
                or (name != "cost_cny" and value != value.to_integral_value())):
            raise DomainError("invalid_argument", "预算额度的精度或范围无效")
        result[name] = value
    return result


def extend(session, plan, increments, expected):
    from finance_multiagent.db.models import Workspace
    from ..runtime.tasks.task_graph import require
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
