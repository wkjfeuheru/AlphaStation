"""Atomicity across the capability and its injected PostgreSQL ledger."""
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text, select, func

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated database required')


def test_second_hold_failure_rolls_back_tokens_and_model_reservation(factory, planned, monkeypatch):
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetEntry
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.shared.errors import DomainError
    with factory() as session:
        plan = root.locked(session, planned)
        workspace = plan.workspace_id
        account = session.get(BudgetAccount, (planned, 'cost_cny'))
        account.limit_amount = 0
        owner = root.claim(session, planned)
        session.commit()
    monkeypatch.setattr(budget, 'require_tier', lambda _: {'model_name': 'fixture', 'price_per_mtok': '1000'})
    call = uuid4()
    token = ROOT_OWNER.set(owner)
    try:
        meter = budget.ModelBudget(workspace, 'main', plan_id=planned)
        with pytest.raises(DomainError, match='预算不足'):
            meter.reserve(call, 'standard', 100, 100)
    finally:
        ROOT_OWNER.reset(token)
    with factory() as session:
        assert session.get(BudgetAccount, (planned, 'tokens')).held == 0
        assert session.get(BudgetEntry, (planned, 'tokens', str(call))) is None
        assert session.scalar(text('SELECT count(*) FROM model_budget_reservations WHERE id=:id'), {'id': call}) == 0


def test_settlement_replay_uses_frozen_price_and_one_ledger_entry(factory, planned, monkeypatch):
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    with factory() as session:
        plan = root.locked(session, planned)
        workspace = plan.workspace_id
        owner = root.claim(session, planned)
        session.commit()
    price = {'model_name': 'fixture', 'price_per_mtok': '1000'}
    monkeypatch.setattr(budget, 'require_tier', lambda _: price)
    call = uuid4()
    token = ROOT_OWNER.set(owner)
    try:
        meter = budget.ModelBudget(workspace, 'main', plan_id=planned)
        meter.reserve(call, 'standard', 100, 100)
        price['price_per_mtok'] = '9000'
        meter.settle(call, 10, 20, 5)
        meter.settle(call, 10, 20, 5)
    finally:
        ROOT_OWNER.reset(token)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(CostLedger).where(CostLedger.id == call)) == 1
        assert session.get(CostLedger, call).cost_cny == Decimal('.03')
        assert session.get(BudgetAccount, (planned, 'tokens')).spent == 30
        assert session.get(BudgetAccount, (planned, 'tokens')).held == 0


@pytest.mark.parametrize("repairing,expected", [(False, 4096), (True, 8192)])
def test_direct_output_reservation_reaches_research_context(factory, planned, monkeypatch, repairing, expected):
    import asyncio
    from finance_multiagent.application.research import context, root_state
    from finance_multiagent.harness.capabilities.budget.middleware import BudgetMiddleware
    from finance_multiagent.harness.core.contracts import ModelRequest
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER

    monkeypatch.setenv("FMA_S5_CONTEXT_LIMIT", "65536")
    monkeypatch.setenv("FMA_S5_OUTPUT_RESERVE", "4096")
    with factory() as session:
        owner = root_state.claim(session, planned)
        session.commit()
    reserve = context.repair_limit(*context._budget()) if repairing else None
    budget = BudgetMiddleware(None, max_output_tokens=reserve or 4096, request_output_tokens=reserve)
    window = context.middleware(output_reserve=reserve)
    request = ModelRequest(messages=[{"role": "user", "content": "核对本期行情"}], tools=[])

    async def receive(value):
        return value

    async def prepare(value):
        return await window.wrap_model_call(value, receive)

    marker = ROOT_OWNER.set(owner)
    try:
        result = asyncio.run(budget.wrap_model_call(request, prepare))
    finally:
        ROOT_OWNER.reset(marker)
    assert result.max_output_tokens == expected
    assert not result.fragments and result.messages[-1] == request.messages[-1]
