"""Locked root reads and the original lease fences in a caller-owned transaction."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.execution import EventReceipt
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.runtime.leases import check_root

def locked(session, plan_id):
    p = session.get(Plan, plan_id, with_for_update=True, populate_existing=True)
    if not p or p.runtime_version != 2:
        raise DomainError('state_conflict', '研究不属于根执行运行时')
    return p


def consume(session, consumer_id, event_id):
    return session.execute(insert(EventReceipt).values(consumer_id=consumer_id, event_id=event_id,
        processed_at=now()).on_conflict_do_nothing().returning(EventReceipt.event_id)).scalar_one_or_none() is not None


def unresolved(session, plan_id):
    return list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == plan_id,
        ToolInvocation.plan_run_id.is_not(None),
        ToolInvocation.status.in_(['running', 'unknown']))))


def guard(session, identity, *, authorized, cancelling=False):
    p = locked(session, identity['plan_id'])
    run = session.get(PlanRun, identity['run_id'], populate_existing=True)
    plan = {name: getattr(p, name) for name in ('current_plan_run_id', 'execution_status', 'plan_version')}
    snapshot = {name: getattr(run, name) for name in ('id', 'status', 'lease_token', 'lease_epoch',
        'resolved_inputs', 'expected_plan_version', 'lease_expires_at')} if run else None
    check_root(identity, plan, snapshot, cancelling=cancelling, now=now)
    if not cancelling and not authorized(session, p):
        raise DomainError('permission_denied', '研究执行权限已撤销或工作区已归档')
    return p, run
