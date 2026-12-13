import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.infrastructure.sandbox import isolated


@pytest.mark.parametrize('value,field', [
    ({'result': {}, 'debug': 'PRIVATE_VALUE', 'missing': []}, 'summary'),
    ({'summary': {'median_pe': 12}, 'rows': []}, 'summary'),
])
def test_broker_result_validation_reaches_program_diagnostic(tmp_path, value, field):
    identity = uuid4()
    job = SimpleNamespace(scope=identity, folder=tmp_path, connected=False,
                          finished_frame=False, calls={}, spec=SimpleNamespace(language='javascript', outputs=[]))
    async def receive():
        reader = asyncio.StreamReader()
        reader.feed_data(isolated.serialize({'type': 'result', 'stage_id': str(identity), 'result': value, 'files': {}}))
        reader.feed_eof()
        await isolated.connection(job, reader, SimpleNamespace(close=lambda: None))
    asyncio.run(receive())
    path = tmp_path / 'diagnostic.json'
    assert path.exists(), 'broker silently discarded the result contract failure'
    diagnostic = json.loads(path.read_text())
    assert diagnostic['code'] == 'result_contract_invalid'
    assert any(issue['path'] == field for issue in diagnostic['issues'])
    assert 'PRIVATE_VALUE' not in path.read_text()
    assert not (tmp_path / 'result.json').exists()
    from finance_multiagent.harness.runtime.programs import drive
    from finance_multiagent.shared.errors import DomainError
    broker = SimpleNamespace(inspect=lambda _: {'status': 'exited', 'error': 'sandbox_program_failed', 'diagnostic': diagnostic})
    with pytest.raises(DomainError, match='summary') as failure:
        drive(SimpleNamespace(language='javascript', id=identity), broker=broker, authorize=lambda _: None, answer=lambda _: None)
    assert failure.value.details['code'] == 'result_contract_invalid'


def test_valid_result_is_still_captured(tmp_path):
    (tmp_path / 'export').mkdir()
    job = SimpleNamespace(folder=tmp_path, finished_frame=False, calls={}, spec=SimpleNamespace(language='javascript', outputs=[]))
    isolated.capture(job, {'type': 'result', 'stage_id': str(uuid4()), 'result': {'summary': '{}'}, 'files': {}})
    assert json.loads((tmp_path / 'result.json').read_text())['result']['summary'] == '{}'


def test_extra_outer_metadata_reuses_valid_result_and_records_repair(tmp_path):
    (tmp_path / 'export').mkdir()
    job = SimpleNamespace(folder=tmp_path, finished_frame=False, calls={}, spec=SimpleNamespace(language='javascript', outputs=[]))
    isolated.capture(job, {'type': 'result', 'stage_id': str(uuid4()),
        'result': {'summary': '{"value":7}', 'missing': [], 'debug': 'PRIVATE_VALUE'}, 'files': {}})
    saved = json.loads((tmp_path / 'result.json').read_text())
    assert saved['result']['summary'] == '{"value":7}'
    assert saved['envelope_recovery']['code'] == 'result_contract_invalid'
    assert saved['envelope_recovery']['issues'][0]['path'] == 'debug'
    assert 'PRIVATE_VALUE' not in (tmp_path / 'result.json').read_text()
    assert job.finished_frame


def test_recovery_does_not_bypass_missing_file_or_unsettled_calls(tmp_path):
    job = SimpleNamespace(folder=tmp_path, finished_frame=False, calls={'pending': {}},
                          spec=SimpleNamespace(language='javascript', outputs=[]))
    with pytest.raises(ValueError):
        isolated.capture(job, {'type': 'result', 'stage_id': str(uuid4()),
            'result': {'summary': '{}', 'debug': 1}, 'files': {}})
    assert not (tmp_path / 'result.json').exists()
