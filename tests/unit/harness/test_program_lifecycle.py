from types import SimpleNamespace
import pytest

from finance_multiagent.harness.runtime.programs import ProgramLifecycle
from finance_multiagent.shared.errors import DomainError


def test_unconfirmed_stop_does_not_release_capacity_or_settle_failure():
    calls = []

    def launch():
        raise DomainError('sandbox_unavailable', 'offline')

    def stop(identity):
        calls.append(('stop', identity))
        raise DomainError('sandbox_unavailable', 'offline')

    backend = SimpleNamespace(launch=launch, failure=lambda *args: calls.append(('failure', args)),
                              release=lambda *args: calls.append(('release', args)))
    with pytest.raises(DomainError) as error:
        ProgramLifecycle(backend, SimpleNamespace(stop=stop)).execute('execution')
    assert error.value.code == 'sandbox_stop_unconfirmed'
    assert calls == [('stop', 'execution')]


def test_completed_program_reuses_saved_result_without_sandbox_io():
    backend = SimpleNamespace(launch=lambda: SimpleNamespace(status='succeeded', result={'summary': 'saved'}))
    assert ProgramLifecycle(backend, object()).execute('execution') == {'summary': 'saved'}


def test_failed_program_reports_safe_exception_location_and_tool():
    from finance_multiagent.harness.runtime.programs import drive, ProgramSnapshot
    from finance_multiagent.shared.clock import now
    broker = SimpleNamespace(inspect=lambda _: {'status': 'exited', 'error': 'sandbox_program_failed',
        'diagnostic': {'kind': 'ReferenceError', 'code': 'program_exception', 'line': 3,
                       'tool': None, 'request_id': None}})
    with pytest.raises(DomainError) as error:
        drive(ProgramSnapshot('id', 'javascript', now(), 'running', None), broker=broker,
              authorize=lambda _: None, answer=lambda _: None)
    assert 'ReferenceError' in error.value.message and '3' in error.value.message
