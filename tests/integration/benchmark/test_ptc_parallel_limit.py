"""Real JS runner, Broker and host pool agree on the per-program call limit."""
from datetime import datetime, timedelta, timezone
import json
import os
from threading import Event, Lock
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(os.getenv('FMA_BENCH_INTEGRATION') != '1', reason='dedicated benchmark Docker stack required')


@pytest.mark.parametrize('overflow', [False, True])
def test_real_runner_and_host_enforce_ten_inflight_calls(overflow):
    from finance_multiagent.application import runtime as app
    from finance_multiagent.harness.runtime.programs import ProgramSnapshot, drive
    broker = app.sandbox()
    identity = uuid4()
    call = "async i=>(await tools.call('calculate',{index:i},'c'+i)).value"
    body = (f"const v=await Promise.allSettled(Array.from({{length:11}},(_,i)=>({call})(i))); "
            "return {summary:JSON.stringify(v.map(x=>x.status==='fulfilled'?x.value:x.reason.message))};"
            if overflow else
            f"const v=await tools.mapLimit(Array.from({{length:23}},(_,i)=>i),{call}); return {{summary:JSON.stringify(v)}};")
    deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
    payload = {'language': 'javascript', 'image': broker.images()['javascript'],
               'fingerprint': 'sha256:' + identity.hex * 2, 'deadline': deadline.timestamp(),
               'code': 'export default async function({tools}) {' + body + '}',
               'inputs': {}, 'materials': {}, 'files': {}, 'outputs': [],
               'contracts': {'calculate': 'v1'}, 'in_flight': 10}
    gate, lock = Event(), Lock()
    active = peak = 0
    def answer(frame):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 10:
                gate.set()
        gate.wait(3)
        with lock:
            active -= 1
        return {'status': 'ok', 'result': {'value': frame.arguments['index']}}
    try:
        broker.request('POST', f'executions/{identity}', payload=payload)
        result = drive(ProgramSnapshot(identity, 'javascript', deadline, 'running', None),
                       broker=broker, authorize=lambda _: None, answer=answer)
        envelope = result['result']
        if 'result' in envelope:
            envelope = envelope['result']
        values = json.loads(envelope['summary'])
        assert peak == 10
        assert values == (list(range(10)) + ['tool_concurrency'] if overflow else list(range(23)))
    finally:
        gate.set()
        broker.cleanup(identity)
    assert broker.inspect(identity) is None
