"""Execution ledger operations sharing the caller's transaction and Plan lock."""
from decimal import Decimal
from sqlalchemy import select
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
from finance_multiagent.infrastructure.persistence.models.execution import BudgetEntry
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.capabilities.budget.policy import DIMENSIONS, amounts

def ready(session, plan_id):
    rows = list(session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == plan_id)))
    return len(rows) == len(DIMENSIONS) and all(row.limit_amount is not None for row in rows)


def _lock(session, plan_id):
    plan = session.get(Plan, plan_id, with_for_update=True, populate_existing=True)
    if not plan:
        raise DomainError('resource_not_found', '研究不存在')
    return plan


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


def hold(session, plan_id, dimension, identity, amount, *, closure=False, task_id=None):
    row = account(session, plan_id, dimension)
    amount = Decimal(str(amount))
    if not amount.is_finite() or amount < 0:
        raise DomainError('invalid_argument', '预算保留量无效')
    previous = session.get(BudgetEntry, (plan_id, dimension, identity))
    if previous:
        if previous.held != amount or previous.closure != closure:
            raise DomainError('idempotency_conflict', '同一预算身份不能改变载荷')
        return previous
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    owner = TASK_OWNER.get()
    task_id = task_id or (owner.get("task_id") if owner and owner["plan_id"] == plan_id else None)
    if task_id is not None:
        from sqlalchemy import case, func
        from finance_multiagent.infrastructure.persistence.models.models import Task
        from finance_multiagent.shared.errors import require
        task = session.get(Task, task_id)
        require(task is not None and task.plan_id == plan_id, "permission_denied", "子预算归属不匹配")
        plan = session.get(Plan, plan_id)
        limits = (plan.root_spec or {}).get("harness_profile", {}).get("child_budget", {})
        limit = limits.get(dimension)
        if limit is not None:
            used = session.scalar(select(func.coalesce(func.sum(case(
                (BudgetEntry.status == 'held', BudgetEntry.held), else_=BudgetEntry.amount)), 0)).where(
                BudgetEntry.plan_id == plan_id, BudgetEntry.task_id == task_id, BudgetEntry.dimension == dimension))
            require(used + amount <= Decimal(limit), "quota_exceeded", "子任务预算已耗尽",
                    {"scope": "subagent", "task_id": str(task_id), "dimension": dimension})
    available = row.limit_amount
    if available is not None:
        available -= 0 if closure else row.closure_reserve
        if row.spent + row.held + amount > available:
            raise DomainError('quota_exceeded', f'{dimension} 预算不足',
                              {"requested_increase":{dimension:str(row.spent + row.held + amount - available)}})
    entry = BudgetEntry(plan_id=plan_id, dimension=dimension, identity=identity, held=amount, task_id=task_id,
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


