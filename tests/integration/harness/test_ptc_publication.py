"""Persisted publication gates; snapshots represent already captured sandbox output."""
import os
from types import SimpleNamespace

import pytest

from finance_multiagent.application.research import branches, delegation, programs, root_state
from finance_multiagent.application.research.program_tools import ProgramTransactions
from finance_multiagent.application.compat.profiles import from_legacy
from finance_multiagent.harness.capabilities.ptc.middleware import ExecuteCode
from finance_multiagent.infrastructure.persistence import tool_receipts
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation, BudgetAccount
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from finance_multiagent.shared.errors import DomainError

pytestmark = pytest.mark.skipif(os.getenv('FMA_S4_TEST') != '1', reason='isolated stores and broker required')


@pytest.fixture
def captured(factory, planned):
    with factory() as session:
        plan = root_state.locked(session, planned)
        plan.root_spec = {**plan.root_spec, 'harness_profile': from_legacy('hybrid').to_dict()}
        owner = root_state.claim(session, planned)
        delegation.dispatch(session, owner, {'role_id': 'financial_analyst', 'base_version': 1,
            'goal': '验证结果发布', 'task_grant': {'tools': ['read', 'execute_code'], 'skills': []}},
            request_id='publication')
        child, = branches.claim(session, planned, capacity=1)
        session.commit()
    request = ExecuteCode(tools=['read'], code='export default async () => ({summary:"captured"});')
    transactions = ProgramTransactions(child, None)
    logical = 'program:publication'
    prepared = transactions.prepare(request, None, logical, request.model_dump(mode='json'))
    _, row_id, frozen = transactions.reserve(prepared.program, logical)
    with factory() as session:
        plan, task, run, row = programs.scope(session, child, row_id)
        programs.source(session, plan, task, run, row, prepared.program)
        programs.store.change(session, row, 'export_pending')
        session.commit()
    case = SimpleNamespace(owner=child, row=row, call_id=prepared.invocation_id,
                           transactions=transactions, request=request, logical=logical,
                           program=prepared.program, frozen=frozen,
                           snapshot={'result': {'summary': 'captured'}, 'files': {}})
    try:
        yield case
    finally:
        with factory() as session:
            row = session.get(SandboxExecution, row_id)
            if row.status != 'succeeded':
                programs.store.change(session, row, 'cancelled')
            session.commit()


def test_publication_excludes_only_enclosing_call_and_settles_after_publish(factory, captured):
    case = captured
    result = programs.publish(case.owner, case.row, case.snapshot)
    with factory() as session:
        assert session.get(SandboxExecution, case.row.id).status == 'succeeded'
        assert session.get(ToolInvocation, case.call_id).status == 'running'
        account = session.get(BudgetAccount, (case.row.plan_id, 'tool_calls'))
        assert account.held == 1 and account.spent == 0
    case.transactions.complete(case.call_id, case.row.id, result)
    case.transactions.complete(case.call_id, case.row.id, result)
    cached = case.transactions.prepare(case.request, None, case.logical, case.request.model_dump(mode='json'))
    assert cached.cached and cached.result == result
    with factory() as session:
        account = session.get(BudgetAccount, (case.row.plan_id, 'tool_calls'))
        assert account.spent == 1 and account.held == 0


@pytest.mark.parametrize('mismatch', ['unknown', 'tool', 'logical', 'owner'])
def test_unknown_or_mismatched_enclosing_receipt_blocks_publication(factory, captured, mismatch):
    case = captured
    with factory() as session:
        call = session.get(ToolInvocation, case.call_id)
        if mismatch == 'unknown':
            call.status = 'unknown'
        elif mismatch == 'tool':
            call.tool = 'read'
        elif mismatch == 'logical':
            call.logical_call_id += ':different'
        elif mismatch == 'owner':
            root_run = root_state.locked(session, case.row.plan_id).current_plan_run_id
            call.task_run_id = None
            call.plan_run_id = root_run
        session.commit()
    with pytest.raises(DomainError) as error:
        programs.publish(case.owner, case.row, case.snapshot)
    assert error.value.code == 'unknown_call'
    with factory() as session:
        assert session.get(SandboxExecution, case.row.id).status == 'export_pending'


@pytest.mark.parametrize('state', ['running', 'unknown'])
def test_other_pending_call_is_not_excluded(factory, captured, state):
    case = captured
    with factory() as session:
        plan, _, run, _ = programs.scope(session, case.owner, case.row.id)
        other, _ = tool_receipts.begin(session, plan, run, 'program:different', 'execute_code', {})
        other.status = state
        session.commit()
    with pytest.raises(DomainError) as error:
        programs.publish(case.owner, case.row, case.snapshot)
    assert error.value.code == 'unknown_call'


@pytest.mark.parametrize('restriction', ['no_code', 'tool_grant'])
def test_revocation_still_prevents_publication(factory, captured, restriction):
    case = captured
    with factory() as session:
        plan = root_state.locked(session, case.row.plan_id)
        if restriction == 'no_code':
            plan.orchestration = {**plan.orchestration,
                                  'constraints': {**plan.orchestration['constraints'], 'no_code': True}}
        else:
            plan.root_spec = {**plan.root_spec,
                              'tool_grant': {**plan.root_spec['tool_grant'], 'deny': ['execute_code']}}
        session.commit()
    with pytest.raises(DomainError) as error:
        programs.publish(case.owner, case.row, case.snapshot)
    assert error.value.code == 'permission_denied'
    with factory() as session:
        assert session.get(ToolInvocation, case.call_id).status == 'running'
        assert session.get(SandboxExecution, case.row.id).status == 'export_pending'


@pytest.mark.parametrize('enclosing_state', ['running', 'unknown'])
def test_captured_output_can_resume_on_new_task_run_without_reexecuting(factory, captured, monkeypatch, enclosing_state):
    from finance_multiagent.application.research import planning as graph
    case = captured
    write_outputs = programs.store.write_outputs
    def offline(*args):
        raise OSError('injected output store outage')
    monkeypatch.setattr(programs.store, 'write_outputs', offline)
    with pytest.raises(DomainError) as error:
        programs.publish(case.owner, case.row, case.snapshot)
    assert error.value.code == 'sandbox_export_pending'
    monkeypatch.setattr(programs.store, 'write_outputs', write_outputs)
    with factory() as session:
        _, task, run, _ = programs.scope(session, case.owner, case.row.id)
        run.status, run.lease_expires_at = 'waiting', None
        graph.transition(session, task, 'WAITING', 'sandbox_export_pending')
        next_owner, = branches.claim(session, case.row.plan_id, capacity=1)
        session.commit()
    assert next_owner['run_id'] != case.owner['run_id']
    transactions = ProgramTransactions(next_owner, None)
    prepared = transactions.prepare(case.request, None, case.logical, case.request.model_dump(mode='json'))
    state, row_id, _ = transactions.reserve(prepared.program, case.logical)
    assert state == 'export_pending' and row_id == case.row.id and prepared.invocation_id == case.call_id
    if enclosing_state == 'unknown':
        with factory() as session:
            session.get(ToolInvocation, case.call_id).status = 'unknown'
            session.commit()
        with pytest.raises(DomainError) as error:
            programs.publish(next_owner, case.row, case.snapshot)
        assert error.value.code == 'unknown_call'
        return
    result = programs.publish(next_owner, case.row, case.snapshot)
    transactions.complete(case.call_id, row_id, result)
    assert transactions.prepare(case.request, None, case.logical, case.request.model_dump(mode='json')).cached
    with factory() as session:
        call = session.get(ToolInvocation, case.call_id)
        assert call.status == 'succeeded' and call.task_run_id == case.owner['run_id']
        assert session.get(BudgetAccount, (case.row.plan_id, 'tool_calls')).spent == 1


def test_impossible_capacity_precedes_receipt_but_allows_replay(factory, captured, monkeypatch):
    case = captured
    result = programs.publish(case.owner, case.row, case.snapshot)
    case.transactions.complete(case.call_id, case.row.id, result)

    def reject(slots):
        raise DomainError("sandbox_capacity", "insufficient slots")

    monkeypatch.setattr(programs.store, "check_capacity", reject)
    payload = case.request.model_dump(mode="json")
    assert case.transactions.prepare(case.request, None, case.logical, payload).cached
    with pytest.raises(DomainError) as error:
        case.transactions.prepare(case.request, None, "program:impossible", payload)
    assert error.value.code == "sandbox_capacity"
    with factory() as session:
        assert tool_receipts.latest(session, case.row.plan_id, "program:impossible") is None
        account = session.get(BudgetAccount, (case.row.plan_id, "tool_calls"))
        assert (account.spent, account.held) == (1, 0)


@pytest.mark.parametrize("failure", ["full", "deadline", "reduced"])
def test_unstarted_capacity_failure_settles_once(factory, captured, monkeypatch, failure):
    tx = captured.transactions
    logical = "program:unstarted"
    request = captured.request
    payload = request.model_dump(mode="json")
    prepared = tx.prepare(request, None, logical, payload)
    if failure == "full":
        monkeypatch.setattr(programs.store, "queued_count", lambda session: 1000)
    elif failure == "deadline":
        def expire(session, row):
            programs.store.change(session, row, "failed", "sandbox_capacity")
            return False
        monkeypatch.setattr(programs.store, "reserve", expire)
    else:
        def reject(session, row):
            raise DomainError("sandbox_capacity", "capacity reduced")
        monkeypatch.setattr(programs.store, "reserve", reject)
    if failure == "deadline":
        assert tx.reserve(prepared.program, logical)[0] == "failed"
    else:
        with pytest.raises(DomainError) as error:
            tx.reserve(prepared.program, logical)
        assert error.value.code == "sandbox_capacity"
    with pytest.raises(DomainError) as replay:
        tx.prepare(request, None, logical, payload)
    assert replay.value.code == "sandbox_capacity"
    with factory() as session:
        call = session.get(ToolInvocation, prepared.invocation_id)
        assert (call.status, call.error) == ("failed", "sandbox_capacity")
        assert call.completed_at is not None
        account = session.get(BudgetAccount, (captured.row.plan_id, "tool_calls"))
        assert (account.spent, account.held) == (1, 1)
        _, task, _, _ = programs.scope(session, captured.owner)
        row = programs.store.prior(session, task, logical)
        if failure == "full":
            assert row is None
        else:
            assert (row.status, row.error, row.started_at) == ("failed", "sandbox_capacity", None)


def test_capacity_exception_cannot_settle_an_executed_program(factory, captured, monkeypatch):
    def reject(*args, **kwargs):
        raise DomainError("sandbox_capacity", "unexpected late failure")

    monkeypatch.setattr(programs, "next_ticket", reject)
    with pytest.raises(DomainError) as error:
        captured.transactions.reserve(captured.program, captured.logical)
    assert error.value.code == "sandbox_capacity"
    with factory() as session:
        assert session.get(ToolInvocation, captured.call_id).status == "running"
        assert session.get(SandboxExecution, captured.row.id).status == "export_pending"


def test_two_slot_program_respects_both_capacity_limits(monkeypatch):
    monkeypatch.setenv("FMA_S4_GLOBAL_SLOTS", "2")
    monkeypatch.setenv("FMA_S4_WORKSPACE_SLOTS", "1")
    with pytest.raises(DomainError) as error:
        programs.store.check_capacity(2)
    assert error.value.code == "sandbox_capacity"
    monkeypatch.setenv("FMA_S4_WORKSPACE_SLOTS", "2")
    assert programs.store.check_capacity(2) == (2, 2)
    monkeypatch.setenv("FMA_S4_GLOBAL_SLOTS", "1")
    with pytest.raises(DomainError) as error:
        programs.store.check_capacity(2)
    assert error.value.code == "sandbox_capacity"
