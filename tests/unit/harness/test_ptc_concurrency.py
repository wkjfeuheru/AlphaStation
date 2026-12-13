"""The per-program cap must agree at the wire and host execution boundaries."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT
from finance_multiagent.harness.runtime.programs import drive
from finance_multiagent.infrastructure.sandbox import isolated


def frames(identity, count):
    return [{'protocol_version': 1, 'stage_id': str(identity), 'request_id': f'c{i}',
             'call_seq': i + 1, 'tool_ref': 'calculate', 'schema_version': 'v1', 'arguments': {}}
            for i in range(count)]


def test_ten_host_calls_can_run_together():
    identity = uuid4()
    remaining = {r['request_id']: r for r in frames(identity, 10)}
    gate, lock = Event(), Lock()
    active = peak = 0
    def answer(frame):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 10:
                gate.set()
        gate.wait(.5)
        with lock:
            active -= 1
        return {'status': 'ok', 'result': frame.request_id}
    broker = SimpleNamespace(
        inspect=lambda _: {'status': 'running', 'calls': list(remaining.values())} if remaining
                          else {'status': 'exited', 'error': None},
        request=lambda _, path, **kwargs: remaining.pop(path.rsplit('/', 1)[-1]))
    row = SimpleNamespace(id=identity, language='javascript', deadline=datetime.now(timezone.utc) + timedelta(seconds=10))
    drive(row, broker=broker, authorize=lambda _: None, answer=answer)
    assert peak == 10


def test_completed_call_is_replied_without_unconditional_poll_delay(monkeypatch):
    from finance_multiagent.harness.runtime import programs
    identity = uuid4()
    remaining = frames(identity, 1)
    sleeps = []
    class ImmediatePool:
        def __init__(self, **_): pass
        def submit(self, callback, frame):
            from concurrent.futures import Future
            future = Future()
            future.set_result(callback(frame))
            return future
        def shutdown(self, **_): pass
    monkeypatch.setattr(programs, 'ThreadPoolExecutor', ImmediatePool)
    monkeypatch.setattr(programs, 'sleep', sleeps.append)
    broker = SimpleNamespace(
        inspect=lambda _: {'status': 'running', 'calls': remaining[:]} if remaining else {'status': 'exited'},
        request=lambda *_args, **_kwargs: remaining.clear())
    row = SimpleNamespace(id=identity, language='javascript', deadline=datetime.now(timezone.utc) + timedelta(seconds=10))
    drive(row, broker=broker, authorize=lambda _: None, answer=lambda _: {'status': 'ok', 'result': {}})
    assert sleeps == []


@pytest.mark.parametrize('limit', [10, 3])
def test_broker_accepts_limit_and_rejects_next_call(tmp_path, limit):
    assert MAX_INFLIGHT == 10
    assert isolated.Start.model_fields['in_flight'].default == 10
    assert isolated.Start.model_json_schema()['properties']['in_flight']['maximum'] == 10
    identity = uuid4()
    job = SimpleNamespace(scope=identity, folder=tmp_path, connected=False, finished_frame=False,
                          last_seq=0, calls={}, spec=SimpleNamespace(language='javascript',
                          contracts={'calculate': 'v1'}, in_flight=limit))
    replies = []
    class Writer:
        def write(self, value): replies.append(json.loads(value[4:]))
        async def drain(self): pass
        def close(self): pass
    async def receive():
        reader = asyncio.StreamReader()
        for frame in frames(identity, limit + 1):
            reader.feed_data(isolated.serialize({'type': 'call', **frame}))
        reader.feed_eof()
        await isolated.connection(job, reader, Writer())
    asyncio.run(receive())
    assert len(job.calls) == limit
    assert replies == [{'request_id': f'c{limit}', 'status': 'error', 'error': 'tool_concurrency'}]
