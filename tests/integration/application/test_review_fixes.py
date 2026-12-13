"""Review regressions against an explicitly isolated PostgreSQL database."""
from datetime import timedelta
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.events import outbox
from finance_multiagent.application.research import root_state as root

pytestmark = pytest.mark.skipif(os.getenv('FMA_REVIEW_TEST') != '1', reason='requires isolated review database')


@pytest.mark.parametrize('database_error', [False, True])
def test_outbox_receipt_retry_is_atomic(factory, planned, monkeypatch, database_error):
    from finance_multiagent.infrastructure.persistence.models.execution import EventReceipt
    with factory() as s:
        event = root.emit(s, planned, 'review.fixture', {})
        ident = event.id
        s.info.pop('outbox_ids', None)
        s.commit()
    attempts = []
    def handle(session, row):
        assert root.consume(session, 'review-test', row.id)
        session.get(Plan, planned).title = 'processed'
        session.flush()
        attempts.append(True)
        if len(attempts) == 1:
            if database_error:
                session.add(EventReceipt(consumer_id='review-test', event_id=row.id, processed_at=now()))
                session.flush()
            raise RuntimeError('failure after consumer receipt')
    monkeypatch.setattr(outbox, '_handle', handle)
    with factory() as s:
        assert not outbox.deliver(s, s.get(outbox.Outbox, ident))
        s.commit()
    with factory() as s:
        row = s.get(outbox.Outbox, ident)
        assert row.status == 'pending' and row.attempts == 1
        assert s.get(Plan, planned).title != 'processed'
        assert s.scalar(select(func.count()).select_from(EventReceipt).where(EventReceipt.event_id == ident)) == 0
        assert outbox.deliver(s, row)
        s.commit()
    with factory() as s:
        assert s.get(outbox.Outbox, ident).status == 'sent'
        assert s.get(Plan, planned).title == 'processed'
        assert s.scalar(select(func.count()).select_from(EventReceipt).where(EventReceipt.event_id == ident)) == 1


def test_memory_claim_persists_lease_and_excludes_active_job(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
    from finance_multiagent.application.research.memory import claim_job
    with factory.begin() as s:
        plan = s.get(Plan, planned)
        job = MemoryJob(id=uuid4(), source_event_id=uuid4(), workspace_id=plan.workspace_id,
            actor_id=UUID(plan.root_spec['initiator_id']), logical_id=uuid4(), expected_revision=0,
            payload={'text': 'test'}, payload_hash='hash', status='pending', attempts=0,
            available_at=now(), created_at=now())
        s.add(job)
        ident = job.id
    with factory() as s:
        job = claim_job(s)
        assert job.id == ident and job.status == 'running' and job.attempts == 1
        assert job.lease_until > now()
    with factory() as s:
        assert claim_job(s) is None
    from sqlalchemy import delete
    with factory.begin() as s:
        s.execute(delete(MemoryJob).where(MemoryJob.id == ident))


def test_revoked_checkpoint_and_later_paraphrase_are_hidden(factory, planned):
    from finance_multiagent.harness.core.messages import AIMessage
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    from finance_multiagent.application.conversations.runner import committed_history
    with factory.begin() as s:
        plan = s.get(Plan, planned)
        thread = Thread(id=uuid4(), workspace_id=plan.workspace_id, created_by='test',
                        created_at=now(), updated_at=now())
        s.add(thread)
        s.flush()
        turns = []
        for seq in (1, 2, 3):
            turn = Turn(id=uuid4(), workspace_id=plan.workspace_id, thread_id=thread.id, seq=seq,
                status='running' if seq == 3 else 'succeeded', input_json={'content': 'request'},
                answer_json={'content': 'secret paraphrase'}, created_at=now(),
                checkpoint_id='saved' if seq == 2 else None)
            s.add(turn)
            turns.append(turn)
        policy = SourcePolicy(id=uuid4(), workspace_id=plan.workspace_id, source='fixture', tool='read', version=1,
            basis='test', use={'read': True, 'retention': 'response'}, valid_until=now()+timedelta(days=1), created_at=now())
        s.add(policy)
        ref = ProvenanceRecord(id=uuid4(), workspace_id=plan.workspace_id, turn_id=turns[0].id,
            agent='main', source='fixture', created_at=now())
        s.add(ref)
        s.flush()
        s.add(ProvenanceAccess(provenance_id=ref.id, policy_id=policy.id, workspace_id=plan.workspace_id,
                              expires_at=now()-timedelta(seconds=1), state='expired'))
        current = turns[-1].id
    with factory() as s:
        turn = s.get(Turn, current)
        checkpoint = {'channel_values': {'messages': [AIMessage(content='secret checkpoint')]}}
        history = committed_history(s, turn, lambda _: checkpoint)
        assert len(history) == 4
        assert 'secret' not in str(history)


def test_extended_execution_account_controls_model_reservation(factory, planned, monkeypatch):
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.application.research import budget as execution_budget
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    with factory() as s:
        plan = s.get(Plan, planned)
        workspace = s.get(Workspace, plan.workspace_id)
        workspace.turn_limit_cny = 1
        workspace.turn_warn_cny = 0
        account = s.get(BudgetAccount, (plan.id, 'cost_cny'))
        account.limit_amount, account.spent = 3, 3
        workspace.budget_caps = {'cost_cny': '4'}
        s.add(CostLedger(id=uuid4(), workspace_id=workspace.id, plan_id=planned,
                        agent='main', cost_cny=3, created_at=now()))
        s.flush()
        execution_budget.extend(s, plan, {'cost_cny': '1'}, execution_budget.snapshot(s, plan)['budget_version'])
        lease = root.claim(s, planned)
        s.commit()
        ws = workspace.id
    monkeypatch.setattr(budget, 'require_tier', lambda _: {'model_name': 'fixture', 'price_per_mtok': '1000'})
    marker = ROOT_OWNER.set(lease)
    try:
        model = budget.ModelBudget(ws, 'main', plan_id=planned)
        model.reserve(uuid4(), 'standard', 100, 100)
        with factory() as s:
            account = s.get(BudgetAccount, (planned, 'cost_cny'))
            from decimal import Decimal
            assert account.held == Decimal('.2')
        from finance_multiagent.shared.errors import DomainError
        with pytest.raises(DomainError):
            model.reserve(uuid4(), 'standard', 1000, 1000)
    finally:
        ROOT_OWNER.reset(marker)


@pytest.mark.parametrize("phase", ["dispatch", "claim", "finish"])
def test_disabled_automation_owner_cannot_continue_or_publish(factory, planned, phase):
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.automations import runs, service, worker
    from finance_multiagent.composition.worker import turn_actor
    from finance_multiagent.shared.ids import encode_id, decode_id
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        plan = s.get(Plan, planned)
        owner = UUID(plan.root_spec["initiator_id"])
        marker = actor_id.set(owner)
        try:
            task = service.create(s, dict(workspace_id=encode_id("ws", plan.workspace_id), name="测试",
                instructions="研究", schedule_type="daily", schedule_config={"time":"08:00"}))
            if phase != "dispatch":
                job = runs.manual(s, task["id"], "test")
            s.get(User, owner).status = "disabled"
            s.commit()
            row = service.permitted(s, task["id"])
            if phase == "dispatch":
                runs.dispatch_due(s, row.next_run_at)
                assert row.status == "paused" and row.last_run_id is None
            else:
                turn = s.get(Turn, decode_id("tu", job["turn_id"]))
                if phase == "claim":
                    with pytest.raises(DomainError):
                        turn_actor(s, turn)
                turn.status, turn.ended_at = "failed", now()
                s.commit()
                worker.reconcile(s)
                s.commit()
                assert s.get(outbox.Outbox, decode_id("job", job["id"])) is None
        finally:
            actor_id.reset(marker)


@pytest.mark.parametrize('group', ['tier', 'plan', 'workspace'])
def test_cost_group_keys_and_totals_on_postgres(factory, planned, monkeypatch, group):
    from finance_multiagent.application.operations import settings
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    with factory() as s:
        plan = s.get(Plan, planned)
        owner = s.get(User, UUID(plan.root_spec['initiator_id']))
        monkeypatch.setattr(settings, 'current_user', lambda _: owner)
        for tier, plan_id, amount in [('standard', planned, 1), ('standard', planned, 2), ('fast', None, 3)]:
            s.add(CostLedger(id=uuid4(), workspace_id=plan.workspace_id, plan_id=plan_id,
                model_tier=tier, agent='main', cost_cny=amount, created_at=now()))
        s.commit()
        result = settings.cost(session=s, start=None, end=None, group_by=group)
        expected = {'tier': {'fast', 'standard'}, 'plan': {'none', encode_id('pl', planned)},
                    'workspace': {encode_id('ws', plan.workspace_id)}}
        assert {item['key'] for item in result['groups']} == expected[group]
        assert result['total']['model_calls'] == 3 and result['total']['cost_cny'] == '6.000000'
