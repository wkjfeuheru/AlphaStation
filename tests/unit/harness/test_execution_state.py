import importlib.util
import pytest
from finance_multiagent.shared.errors import DomainError


def lifecycle():
    assert importlib.util.find_spec('finance_multiagent.harness.runtime.tasks'), 'persistent execution state contract missing'
    from finance_multiagent.harness.runtime import tasks as execution_state
    return execution_state


def test_terminal_task_cannot_be_reopened():
    state = lifecycle()
    for terminal in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
        with pytest.raises(DomainError):
            state.check_transition(terminal, 'READY')


def test_interrupted_task_must_recover_before_claim_and_cancel_must_settle():
    state = lifecycle()
    state.check_transition('RUNNING', 'RECOVERING')
    state.check_transition('RECOVERING', 'READY')
    state.check_transition('RUNNING', 'CANCELLING')
    state.check_transition('CANCELLING', 'CANCELLED')
    with pytest.raises(DomainError):
        state.check_transition('RECOVERING', 'RUNNING')
    with pytest.raises(DomainError):
        state.check_transition('CANCELLING', 'SUCCEEDED')


def test_root_has_no_ready_state_and_waiting_can_resume():
    state = lifecycle()
    state.check_transition('PENDING', 'RUNNING', root=True)
    state.check_transition('WAITING', 'RUNNING', root=True)
    with pytest.raises(DomainError):
        state.check_transition('PENDING', 'READY', root=True)
