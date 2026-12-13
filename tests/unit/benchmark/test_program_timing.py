from types import SimpleNamespace
import pytest

from benchmarks.harness import sandbox
from benchmarks.harness.tools import SnapshotTools
from finance_multiagent.harness.ports.sandbox import Program
from unit.benchmark.test_harness_benchmark import sample


@pytest.mark.parametrize('declared', [['snapshot_read'], []])
def test_program_telemetry_separates_submission_wait_and_confirmed_cleanup(monkeypatch, declared):
    events = []
    submissions = []
    broker = SimpleNamespace(images=lambda: {'javascript': 'sha256:test'}, request=lambda *_args, **kwargs: submissions.append(kwargs['payload']),
                             cleanup=lambda _: None)
    monkeypatch.setattr(sandbox, 'drive', lambda *_args, **_kwargs: {'result': {'summary': '{}'}})
    book = SimpleNamespace(event=lambda _, value: events.append(value))
    runtime = sandbox.FrozenProgramRuntime({}, SnapshotTools(sample(), book, 'run'), broker, lambda: False, book, 'run')
    runtime.execute(Program(code='return {summary:"{}"}', tools=declared), SimpleNamespace(run=SimpleNamespace(allowed_tools=('snapshot_read',), denied_tools=())))
    assert set(submissions[0]['contracts']) == {'snapshot_read'}
    assert submissions[0]['in_flight'] == 10
    finished = next(e for e in events if e['type'] == 'sandbox.finished')
    assert finished['submit_ms'] >= 0 and finished['wait_ms'] >= 0
    assert finished['elapsed_ms'] + 2 >= finished['submit_ms'] + finished['wait_ms']
    assert finished['business_timings'] == []
    cleaned = next(e for e in events if e['type'] == 'sandbox.cleaned')
    assert cleaned['elapsed_ms'] >= 0 and not runtime.active


def test_explicit_declaration_cannot_expand_current_permissions():
    from finance_multiagent.shared.errors import DomainError
    runtime = sandbox.FrozenProgramRuntime({}, SnapshotTools(sample(), None, 'run'), None, lambda: False, None, 'run')
    with pytest.raises(DomainError):
        runtime.execute(Program(code='return {};', tools=['calculate']), SimpleNamespace(run=SimpleNamespace(allowed_tools=('snapshot_read',), denied_tools=())))


def test_unused_preparation_is_empty_and_released_once():
    operations, released = [], []
    def request(method, route):
        operations.append((method, route))
        return {'status': 'prepared', 'image': 'test'}
    broker = SimpleNamespace(request=request, cleanup=released.append)
    book = SimpleNamespace(event=lambda *_: None)
    runtime = sandbox.FrozenProgramRuntime({}, None, broker, lambda: False, book, 'run')
    runtime.prepare()
    runtime.cleanup()
    runtime.cleanup()
    assert len(released) == 1
    assert operations == [('POST', f'executions/{released[0]}/prepare')]
    assert not runtime.used and not runtime.active


def test_cleanup_failure_is_retried_and_recorded():
    attempts, events = [], []
    def cleanup(identity):
        attempts.append(identity)
        if len(attempts) == 1:
            raise RuntimeError('unconfirmed')
    broker = SimpleNamespace(request=lambda *_: {'status': 'prepared'}, cleanup=cleanup)
    book = SimpleNamespace(event=lambda _, value: events.append(value))
    runtime = sandbox.FrozenProgramRuntime({}, None, broker, lambda: False, book, 'run')
    runtime.prepare()
    runtime.cleanup()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert any(e['type'] == 'sandbox.cleanup_failed' for e in events)
    assert not runtime.active

