"""Real S1 persistence contracts, restricted to the isolated Compose database."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4
import pytest
from sqlalchemy import select, text

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated S1 database required')


@pytest.fixture
def research(factory, request):
    from finance_multiagent.application.research import plans
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.shared.ids import encode_id
    user, workspace = uuid4(), uuid4()
    with factory() as s:
        s.execute(text("INSERT INTO users(id,email,display_name,password_hash) VALUES (:id,:email,'S1','unused')"),
                  {'id': user, 'email': f'{user}@test.invalid'})
        s.execute(text("INSERT INTO workspaces(id,name,owner_id) VALUES (:id,:name,:owner)"),
                  {'id': workspace, 'name': str(workspace), 'owner': user})
        s.commit()
        token = actor_id.set(user)
        try:
            p = plans.create(s, {'workspace_id': encode_id('ws', workspace), 'source': 'direct',
                'mode_rationale': 'single fact', 'inputs': {'question': 'fixture quote'}})
            from finance_multiagent.infrastructure.persistence.execution_budget import configure
            limits = {'tokens': {'limit': '100000'}, 'tool_calls': {'limit': '100'},
                      'execution_ms': {'limit': '600000'}, 'recoveries': {'limit': '10'}}
            limits.update(getattr(request, 'param', {}))
            configure(s, p.id, limits)
            s.commit()
            return p.id
        finally:
            actor_id.reset(token)


def expire(s, owner):
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.shared.clock import now
    s.get(PlanRun, owner['run_id']).lease_expires_at = now() - timedelta(seconds=1)
    s.commit()


def test_new_direct_without_synthetic_task(factory, research):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import Task
    with factory() as s:
        assert list(s.scalars(select(Task).where(Task.plan_id == research))) == []
        assert s.get(Plan, research).execution_status == 'PENDING'


def test_concurrent_claim_fences_stale_commit(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.shared.errors import DomainError
    def claim(_):
        with factory() as s:
            result = root.claim(s, research)
            s.commit()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, range(2)))
    assert sum(c is not None for c in claims) == 1
    owner = next(c for c in claims if c)
    with factory() as s, pytest.raises(DomainError, match='执行权'):
        root.guard(s, {**owner, 'lease_token': uuid4()})


def test_expired_run_recovers_as_new_attempt(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    with factory() as s:
        first = root.claim(s, research)
        s.commit()
        expire(s, first)
        root.recover(s, research)
        s.commit()
        second = root.claim(s, research)
        assert second['run_id'] != first['run_id']
        assert second['lease_epoch'] > first['lease_epoch']
        assert s.get(PlanRun, first['run_id']).status == 'interrupted'
        assert s.get(PlanRun, second['run_id']).supersedes_run_id == first['run_id']
        s.commit()


def test_cancel_requires_settlement_and_blocks_late_success(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        owner = root.claim(s, research)
        s.commit()
        root.cancel(s, research, 'cancel')
        s.commit()
        assert s.get(Plan, research).execution_status == 'CANCELLING'
        with pytest.raises(DomainError):
            root.finish(s, owner, {'summary': 'late'})
        s.rollback()
        root.settle_cancel(s, owner)
        s.commit()
        assert s.get(Plan, research).execution_status == 'CANCELLED'


def test_call_reuse_conflict_and_unknown_recovery(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        owner = root.claim(s, research)
        s.commit()
        call = root.begin_call(s, owner, 'call-1', 'fixture.read', {'ticker': 'A'})
        s.commit()
        root.complete_call(s, owner, call.id, {'value': 12}, provenance_ids=[])
        s.commit()
        assert root.begin_call(s, owner, 'call-1', 'fixture.read', {'ticker': 'A'}).result == {'value': 12}
        with pytest.raises(DomainError):
            root.begin_call(s, owner, 'call-1', 'fixture.read', {'ticker': 'B'})
        s.rollback()
        root.begin_call(s, owner, 'call-2', 'fixture.read', {})
        s.commit()
        expire(s, owner)
        root.recover(s, research)
        s.commit()
        assert root.claim(s, research) is None


def test_events_and_receipts_roll_back_atomically(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    with factory() as s:
        root.emit(s, research, 'fixture.rollback', {})
        s.rollback()
        assert s.scalar(select(PlanEvent).where(PlanEvent.plan_id == research,
            PlanEvent.type == 'fixture.rollback')) is None
        event = root.emit(s, research, 'fixture.commit', {})
        s.commit()
        assert root.consume(s, 'test-subscriber', event.id)
        s.rollback()
        assert root.consume(s, 'test-subscriber', event.id)
        s.commit()
        assert not root.consume(s, 'test-subscriber', event.id)


@pytest.mark.parametrize('research', [{'tool_calls': {'limit': '5', 'reserve': '2'}}], indirect=True)
def test_budget_idempotency_and_closure_protection(factory, research):
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        budget.configure(s, research, {'tool_calls': {'limit': '5', 'reserve': '2'}})
        budget.hold(s, research, 'tool_calls', 'a', 3)
        budget.hold(s, research, 'tool_calls', 'a', 3)
        with pytest.raises(DomainError):
            budget.hold(s, research, 'tool_calls', 'b', 1)
        budget.settle(s, research, 'tool_calls', 'a', 2)
        budget.settle(s, research, 'tool_calls', 'a', 2)
        account = budget.account(s, research, 'tool_calls')
        assert account.spent == 2 and account.held == 0
        budget.hold(s, research, 'tool_calls', 'closure', 3, closure=True)
        s.commit()


def test_success_is_terminal_and_persists_result(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    with factory() as s:
        owner = root.claim(s, research)
        root.finish(s, owner, {'summary': 'fixture result'})
        s.commit()
        assert s.get(Plan, research).execution_status == 'SUCCEEDED'
        assert s.get(PlanRun, owner['run_id']).output_ports['summary'] == 'fixture result'
        assert root.claim(s, research) is None


def test_concurrent_event_sequences(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    def emit(index):
        with factory() as s:
            root.emit(s, research, 'fixture.concurrent', {'index': index})
            s.commit()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(emit, range(12)))
    with factory() as s:
        seqs = list(s.scalars(select(PlanEvent.seq).where(PlanEvent.plan_id == research).order_by(PlanEvent.seq)))
        assert seqs == list(range(1, len(seqs) + 1))


def test_provenance_failure_blocks_result(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        owner = root.claim(s, research)
        call = root.begin_call(s, owner, 'market-1', 'market.quote', {})
        s.commit()
        with pytest.raises(DomainError):
            root.complete_call(s, owner, call.id, {'price': 100}, provenance_ids=['prv_missing'])
        s.rollback()
        assert root.begin_call(s, owner, 'market-1', 'market.quote', {}).result is None


def test_wait_resume_keeps_attempt_and_excludes_wait_time(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    with factory() as s:
        owner = root.claim(s, research)
        root.wait(s, owner, 'user_input')
        s.commit()
        assert s.get(Plan, research).active_since is None
        root.resume(s, research)
        again = root.claim(s, research)
        assert again['run_id'] == owner['run_id'] and again['lease_token'] != owner['lease_token']
        s.commit()


@pytest.mark.parametrize('research', [{'execution_ms': {'limit': '1000000'}, 'recoveries': {'limit': '3'}}], indirect=True)
def test_time_and_recovery_accounting_independent(factory, research):
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.clock import now
    with factory() as s:
        budget.configure(s, research, {'execution_ms': {'limit': '1000000'}, 'recoveries': {'limit': '3'}})
        owner = root.claim(s, research)
        s.get(Plan, research).active_since = now() - timedelta(seconds=5)
        root.wait(s, owner, 'user_input')
        assert budget.account(s, research, 'execution_ms').spent >= 5000
        assert budget.account(s, research, 'recoveries').spent == 0
        s.commit()


@pytest.mark.parametrize("gateway_error",[None, "rate_limited", "upstream_timeout"])
def test_dispatch_persists_gateway_provenance_and_artifact(factory, research, monkeypatch, gateway_error):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import root_worker as root_runtime
    from finance_multiagent.application.research import execution as task_runtime
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    store = object_store()
    if not store.bucket_exists(bucket_name()):
        store.make_bucket(bucket_name())
    with factory() as s:
        s.execute(text("""INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,
            discovered_tools,enabled_tools,created_by) VALUES
            (:id,'s1-fixture','S1','mcp','streamable_http','http://fixture.invalid/mcp',
             '[{"name":"quote","description":"fixture","input_schema":{"type":"object","properties":{}}}]',
             '["quote"]','test') ON CONFLICT(name) DO NOTHING"""), {'id': uuid4()})
        from integration.source_policy_fixture import MARKET_QUERY, authorize_fixture
        authorize_fixture(s, monkeypatch, research, "s1-fixture", "quote", tool_contract=MARKET_QUERY)
        owner = root.claim(s, research)
        s.commit()
    attempts = []
    def upstream(*args):
        attempts.append(1)
        if gateway_error:
            from finance_multiagent.shared.errors import DomainError
            raise DomainError(gateway_error, "测试数据源返回错误")
        return {'price': 12, 'currency': 'CNY'}
    monkeypatch.setattr(task_runtime.REGISTRY, '_upstream', upstream)
    def model(**kwargs):
        import re
        tool = next(t for t in kwargs['tools'] if 'quote' in t.name)
        token = tool_call_id.set('fixture-model-call-1')
        try:
            result = tool.invoke({})
            assert tool.invoke({}) == result
        finally:
            tool_call_id.reset(token)
        return 'fixture quote [来源 ' + re.search(r'prv_[a-f0-9]+', result).group() + ']', {}, 'fixture-checkpoint'
    monkeypatch.setattr(task_runtime, 'run_agent', model)
    root_runtime.dispatch(owner)
    with factory() as s:
        p = s.get(Plan, research)
        assert p.execution_status == {None:'SUCCEEDED', 'rate_limited':'FAILED', 'upstream_timeout':'WAITING'}[gateway_error]
        run = s.get(PlanRun, p.current_plan_run_id)
        if not gateway_error:
            assert run.checkpoint_id == 'fixture-checkpoint'
        evidence = list(s.scalars(select(ProvenanceRecord).where(ProvenanceRecord.plan_id == p.id)))
        assert len(evidence) == 1 and evidence[0].plan_run_id == run.id and evidence[0].task_run_id is None
        call = s.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == p.id))
        assert evidence[0].invocation_id == call.id
        assert call.status == {None:'succeeded','rate_limited':'failed','upstream_timeout':'unknown'}[gateway_error]
        assert attempts == [1]
        if gateway_error == "upstream_timeout":
            from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
            assert s.get(BudgetAccount,(p.id,"tool_calls")).held == 1
        if gateway_error == "rate_limited":
            from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
            assert call.error == 'rate_limited' and call.provenance_ids
            assert s.get(BudgetAccount,(p.id,'tool_calls')).spent == 1
        artifact = s.scalar(select(Artifact).where(Artifact.plan_id == p.id))
        if not gateway_error:
            assert artifact.plan_run_id == run.id and artifact.task_id is None


def test_pause_at_boundary_and_resume_same_root_attempt(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import root_worker as root_runtime
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    with factory() as s:
        owner = root.claim(s, research)
        s.get(Plan, research).pause_requested = True
        s.commit()
    root_runtime.dispatch(owner)
    with factory() as s:
        assert s.get(Plan, research).execution_status == 'WAITING'
        assert s.get(Plan, research).current_plan_run_id == owner['run_id']


def test_root_calculation_receipt_uses_root_identity(factory, research, monkeypatch):
    import json
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import root_worker as root_runtime
    from finance_multiagent.application.research import execution as task_runtime
    from finance_multiagent.application.finance import calculation as pure_calculation
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    with factory() as s:
        p = s.get(Plan, research)
        p.inputs = pure_calculation.freeze_inputs({'direct_mode': 'pure_calculation',
            'calculation': {'operation': 'add', 'values': ['2', '3']}}, actor='user:fixture')
        p.root_spec = {**p.root_spec, 'brief': {'direct_mode': 'pure_calculation'},
            'outputs_spec': {'summary': 'text', 'calculation_receipt': 'artifact'}}
        owner = root.claim(s, research)
        s.commit()
    monkeypatch.setattr(task_runtime, 'sandbox', lambda *a: {'exit_code': 0, 'stdout': '5', 'truncated': False})
    root_runtime.dispatch(owner)
    with factory() as s:
        p = s.get(Plan, research)
        assert p.execution_status == 'SUCCEEDED'
        run = s.get(PlanRun, owner['run_id'])
        from finance_multiagent.shared.ids import decode_id
        a = s.get(Artifact, decode_id('art', run.output_ports['calculation_receipt']['artifact_id']))
        receipt = json.loads(read_artifact(a))
        assert receipt['plan_run_id'].startswith('prun_') and 'task_id' not in receipt


def test_terminal_task_replacement_keeps_old_result_and_dependency_history(factory, research):
    from finance_multiagent.application.research import plans
    from finance_multiagent.application.research import task_lifecycle
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.orchestration import Dependency
    with factory() as s:
        p = s.get(Plan, research)
        def task(key):
            t = plans.entry_task(s, p, {'task_key': key, 'kind': 'agent', 'profile': 'leader',
                'brief': {'objective': key}, 'outputs_spec': {'summary': 'text'}})
            s.add(t)
            s.flush()
            return t
        first, next_task = task('first'), task('next')
        first.status = 'SUCCEEDED'
        s.add(Dependency(plan_id=p.id, from_task_id=first.id, to_task_id=next_task.id))
        s.commit()
        replacement = task_lifecycle.replace_terminal(s, first.id, 'correct input')
        s.commit()
        assert first.status == 'SUCCEEDED' and replacement.id != first.id
        assert replacement.replaces_task_id == first.id
        assert [(e.from_task_id, e.to_task_id) for e in plans.edges(s, p)] == [(replacement.id, next_task.id)]
        old_edge = s.get(Dependency, {'plan_id': p.id, 'from_task_id': first.id,
                                     'to_task_id': next_task.id, 'plan_version': 1})
        assert old_edge is not None and not old_edge.active


def test_cross_workspace_root_call_is_rejected_by_database(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.shared.clock import now
    from sqlalchemy.exc import IntegrityError
    with factory() as s:
        owner = root.claim(s, research)
        s.commit()
        s.add(ToolInvocation(id=uuid4(), workspace_id=uuid4(), plan_id=research,
            plan_run_id=owner['run_id'], logical_call_id='cross-scope', attempt=1,
            tool='fixture', params_hash='test', status='running', provenance_ids=[], created_at=now()))
        with pytest.raises(IntegrityError):
            s.flush()


def test_revoked_initiator_cannot_be_claimed(factory, research):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from uuid import UUID
    with factory() as s:
        p = s.get(Plan, research)
        s.get(User, UUID(p.root_spec['initiator_id'])).status = 'disabled'
        s.commit()
        assert root.claim(s, research) is None
        assert p.execution_status == 'WAITING'
        s.commit()


def test_model_budget_settlement_keeps_root_identity_and_is_idempotent(factory, research, monkeypatch):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from decimal import Decimal
    with factory() as s:
        owner = root.claim(s, research)
        ws = s.get(Plan, research).workspace_id
        s.commit()
    monkeypatch.setattr(budget, 'require_tier', lambda _: {'price_per_mtok': '10', 'model_name': 'fixture'})
    token = ROOT_OWNER.set(owner)
    call_id = uuid4()
    try:
        meter = budget.ModelBudget(ws, 'leader', plan_id=research, task_run_id=owner['run_id'])
        meter.reserve(call_id, 'standard', 10, 50)
        meter.settle(call_id, 10, 20, 100)
        meter.settle(call_id, 10, 20, 100)
    finally:
        ROOT_OWNER.reset(token)
    with factory() as s:
        row = s.get(CostLedger, call_id)
        assert row.plan_run_id == owner['run_id'] and row.task_run_id is None
        assert row.cost_cny == Decimal('0.000300')
        assert s.get(BudgetAccount, (research, 'tokens')).spent == 30


def test_root_detail_and_direct_result_read_no_task_graph(factory, research):
    import json
    from finance_multiagent.application.research import tools as query
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research.requests import plan_view
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.ids import encode_id
    from uuid import UUID
    with factory() as s:
        owner = root.claim(s, research)
        root.finish(s, owner, {'summary': 'root result'})
        s.commit()
        p = s.get(Plan, research)
        token = actor_id.set(UUID(p.root_spec['initiator_id']))
        try:
            detail = plan_view(s, p, detail=True)
            assert detail['tasks'] == [] and detail['plan_runs'][0]['output_ports']['summary'] == 'root result'
            assert detail['snapshot_seq'] > 0 and detail['event_cursor']
            s.rollback()
            answer = json.loads(query._direct_result(encode_id('pl', p.id), lambda: False))
            assert answer['ok'] and answer['summary'] == 'root result'
        finally:
            actor_id.reset(token)


def test_outbox_survives_publish_failure_then_replays_durable_event(factory, research, monkeypatch):
    import json
    from redis.exceptions import ConnectionError
    from finance_multiagent.infrastructure.events import outbox
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.cache.redis import redis_client
    from finance_multiagent.shared.clock import now
    from uuid import uuid4
    with factory() as s:
        p = s.get(Plan, research)
        thread = uuid4()
        s.execute(text("INSERT INTO threads(id,workspace_id,created_by) VALUES (:id,:w,'fixture')"),
                  {'id': thread, 'w': p.workspace_id})
        p.origin_thread_id = thread
        s.commit()
    handler = outbox._handle
    def unavailable(*args):
        raise ConnectionError('isolated fault injection')
    monkeypatch.setattr(outbox, '_handle', unavailable)
    with factory() as s:
        event = root.emit(s, research, 'fixture.after_commit', {'fact': 'persisted'})
        s.commit()
    monkeypatch.setattr(outbox, '_handle', handler)
    with redis_client() as redis:
        with redis.pubsub() as subscriber:
            subscriber.subscribe(f'thread:{thread}')
            subscriber.get_message(timeout=2)
            with factory() as s:
                row = s.get(outbox.Outbox, event.id)
                assert row.status == 'pending' and row.attempts == 1
                row.available_at = now()
                outbox.deliver_ids(s, [event.id])
                assert row.status == 'sent'
            message = subscriber.get_message(timeout=2)
            assert message and json.loads(message['data'])['fact'] == 'persisted'


@pytest.mark.parametrize('research', [{'tool_calls': {'limit': '1'}}], indirect=True)
def test_concurrent_budget_holds_cannot_exceed_limit(factory, research):
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.shared.errors import DomainError
    with factory() as s:
        budget.configure(s, research, {'tool_calls': {'limit': '1'}})
        s.commit()
    def reserve(index):
        with factory() as s:
            try:
                budget.hold(s, research, 'tool_calls', str(index), 1)
                s.commit()
                return True
            except DomainError as error:
                assert error.code == 'quota_exceeded'
                return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(reserve, range(2))) == 1


def test_authenticated_http_create_replay_pause_resume_cancel(factory, research):
    import asyncio
    import httpx
    from uuid import UUID
    from finance_multiagent.composition.web import app
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.application.accounts.auth import hash_password
    from finance_multiagent.shared.ids import encode_id
    with factory() as s:
        plan = s.get(Plan, research)
        user = s.get(User, UUID(plan.root_spec['initiator_id']))
        user.password_hash = hash_password('isolated-S1-fixture-password')
        email, workspace = user.email, encode_id('ws', plan.workspace_id)
        s.commit()
    async def requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://test') as client:
            login = await client.post('/api/v1/auth/login', json={'email': email, 'password': 'isolated-S1-fixture-password'})
            assert login.status_code == 200, login.text
            client.headers['x-csrf-token'] = login.json()['csrf_token']
            body = {'workspace_id': workspace, 'source': 'direct', 'mode_rationale': 'fixture',
                    'inputs': {'question': 'fixture'}}
            first = await client.post('/api/v1/plans', json=body, headers={'Idempotency-Key': 's1-create'})
            assert first.status_code == 201, first.text
            replay = await client.post('/api/v1/plans', json=body, headers={'Idempotency-Key': 's1-create'})
            assert replay.status_code == 201 and replay.json()['id'] == first.json()['id']
            conflict = await client.post('/api/v1/plans', json={**body, 'inputs': {'question': 'different'}},
                                         headers={'Idempotency-Key': 's1-create'})
            assert conflict.status_code == 409
            path = '/api/v1/plans/' + first.json()['id']
            detail = await client.get(path)
            assert detail.status_code == 200 and detail.json()['tasks'] == []
            paused = await client.post(path + '/pause', json={})
            assert paused.status_code == 202 and paused.json()['execution_status'] == 'WAITING', paused.text
            resumed = await client.post(path + '/resume', json={})
            assert resumed.status_code == 202 and resumed.json()['execution_status'] == 'PENDING', resumed.text
            invalid_cursor = await client.get(path + '/events', headers={'Last-Event-ID': 'tampered'})
            assert invalid_cursor.status_code == 400
            cancelled = await client.post(path + '/cancel', json={'reason': 'fixture'})
            assert cancelled.status_code == 200 and cancelled.json()['execution_status'] == 'CANCELLED', cancelled.text
    asyncio.run(requests())


def test_unconfigured_budget_waits_instead_of_starting_unlimited_work(factory, research):
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import root_state as root
    with factory() as s:
        s.get(BudgetAccount, (research, 'tokens')).limit_amount = None
        s.commit()
        assert root.claim(s, research) is None
        assert s.get(Plan, research).execution_status == 'WAITING'


@pytest.mark.parametrize('research', [{'recoveries': {'limit': '0'}},
                                      {'execution_ms': {'limit': '0'}}], indirect=True)
def test_exhausted_budget_waits_before_claim_without_creating_attempt(factory, research):
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import root_state as root
    with factory() as s:
        if s.get(BudgetAccount, (research, 'recoveries')).limit_amount == 0:
            first = root.claim(s, research)
            s.commit()
            expire(s, first)
            root.recover(s, research)
            s.commit()
        before = list(s.scalars(select(PlanRun.id).where(PlanRun.plan_id == research)))
        assert root.claim(s, research) is None
        s.commit()
        assert s.get(Plan, research).execution_status == 'WAITING'
        assert list(s.scalars(select(PlanRun.id).where(PlanRun.plan_id == research))) == before


def test_process_crash_restores_postgres_checkpoint_without_replaying_completed_step(factory, research):
    import subprocess
    import sys
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.execution import RecoveryContext
    from finance_multiagent.application.research import root_state as root
    command = [sys.executable, 'tests/support/root_crash_worker.py', str(research)]
    crashed = subprocess.run([*command, 'crash'], capture_output=True, text=True, timeout=45)
    assert crashed.returncode == 73, crashed.stderr
    with factory() as s:
        first = s.get(Plan, research).current_plan_run_id
        expire(s, {'run_id': first})
        root.recover(s, research)
        s.commit()
    restored = subprocess.run([*command, 'resume'], capture_output=True, text=True, timeout=45)
    assert restored.returncode == 0, restored.stderr
    with factory() as s:
        p = s.get(Plan, research)
        assert p.execution_status == 'SUCCEEDED' and p.current_plan_run_id != first
        assert s.get(PlanRun, p.current_plan_run_id).output_ports == {'value': 43}
        assert len(list(s.scalars(select(ToolInvocation.id).where(ToolInvocation.plan_id == research)))) == 1
        recovery = s.scalar(select(RecoveryContext).where(RecoveryContext.plan_run_id == first))
        assert recovery.checkpoint_ref['thread_id'] == f'plan:{research}:v1'
