"""Offline provider, real SQL leases/gateway/checkpoints and Docker PTC. No paid requests."""
import os
import json
import pytest

pytestmark = pytest.mark.skipif(os.getenv('FMA_BENCH_INTEGRATION') != '1', reason='dedicated benchmark Docker stack required')


def test_dispatch_after_sandbox_failure_with_concurrent_identical_reads(factory, tmp_path, monkeypatch):
    from sqlalchemy import text
    from benchmarks.harness.runtime import execute_run
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.tasks import catalog
    from benchmarks.harness.evaluation import expected, grade
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall
    from unit.benchmark.test_harness_benchmark import sample
    for key in ('PROGRAM_COMPLETION','RESEARCH_SDK'):
        monkeypatch.setenv('FMA_BENCH_'+key, '1')
    monkeypatch.setenv('FMA_RESEARCH_BUDGET_CONFIG', json.dumps({'tokens':{'limit':120000},'tool_calls':{'limit':200},
        'execution_ms':{'limit':600000},'recoveries':{'limit':3},'cost_cny':{'limit':0}}))
    book = ExperimentLedger(tmp_path/'reuse.sqlite', cap=None, input_price=None, output_price=None)
    item = {'run_id':'T1:1:ptc','task':'T1','repeat':1,'mode':'ptc'}
    book.start(item['run_id'], item)
    class Model:
        calls = 0
        def request_size(self, request): return 3000
        async def complete(self, request, context):
            self.calls += 1
            assert self.calls <= 2
            code = """const rows = await research.map(input.symbols, async s=>{
              const [d]=await Promise.all([s.read('financials',['revenue']),s.read('financials',['revenue'])]);
              return s.metrics(await s.calculate('growth',['2023','2024','2025'].map(y=>d[y].revenue)));
            });"""
            if self.calls == 1:
                code += 'return research.result(rows.map(r=>({symbol:r.symbol,metrics:r})));'
            else:
                assert 'nested_metrics' in json.dumps(request.messages,ensure_ascii=False)
                code += 'return research.result(rows,{rank:"cagr:desc"});'
            return ModelResponse(tool_calls=[ToolCall(id=f'program{self.calls}',name='execute_code',arguments={'code':code})],
                                 usage={'input_tokens':100,'output_tokens':10})
    task = catalog()[0]
    snapshot = sample()
    # The default fixture gives every stock the same growth vector. Use three distinct calculations.
    for index, symbol in enumerate(task['symbols']):
        snapshot['records'][symbol]['financials']['2025']['revenue'] += index
    result = execute_run(factory,snapshot,task,item,book,model=Model())
    assert result['failure'] is None, result
    assert grade(task,result['parsed_answer'],expected(snapshot,[task])['T1'],result['observed_refs'])['success']
    usage = book.usage(item['run_id'])
    assert usage['business_calls'] == 18
    assert usage['logical_business_calls'] == 18
    assert len(result['reads']) == 12
    with factory() as session:
        ids = {str(i) for i in session.scalars(text("SELECT id FROM tool_invocations WHERE plan_id=:p "
               "AND tool IN ('snapshot_read','calculate') AND status='succeeded'"), {'p':result['plan_id']})}
    assert len(ids) == usage['business_calls']
    with book.transaction() as db:
        events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events ORDER BY seq')]
    assert len([e for e in events if e['type']=='sandbox.cleaned']) == 2


def test_preloaded_program_with_host_metadata_reaches_first_checkpoint(factory, tmp_path, monkeypatch):
    from benchmarks.harness.runtime import execute_run
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.tasks import catalog
    from benchmarks.harness.evaluation import expected, grade
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall
    from unit.benchmark.test_harness_benchmark import sample
    from sqlalchemy import text
    monkeypatch.setenv('FMA_BENCH_PROGRAM_COMPLETION', '1')
    monkeypatch.setenv('FMA_BENCH_RESEARCH_SDK', '1')
    monkeypatch.setenv('FMA_BENCH_PREPARE_JS', '1')
    monkeypatch.setenv('FMA_RESEARCH_BUDGET_CONFIG', json.dumps({'tokens':{'limit':120000},'tool_calls':{'limit':200},
        'execution_ms':{'limit':600000},'recoveries':{'limit':3},'cost_cny':{'limit':0}}))
    book = ExperimentLedger(tmp_path/'research.sqlite', cap=None, input_price=None, output_price=None)
    item = {'run_id':'T1:1:ptc','task':'T1','repeat':1,'mode':'ptc'}
    book.start(item['run_id'], item)
    class Model:
        calls = 0
        def request_size(self, request): return 3000
        async def complete(self, request, context):
            self.calls += 1
            assert self.calls == 1
            assert {'calculate','snapshot_read'} <= {t['name'] for t in request.tools}
            code = """const rows = await research.map(input.symbols, async s=>{
              const d=await s.read('financials',['revenue']);
              const row=s.metrics(await s.calculate('growth',['2023','2024','2025'].map(y=>d[y].revenue)));
              delete row.period; return row;
            });
            return tools.result({rows,ranking:research.rank(rows,'cagr:desc'),selected:[],summary:{},_diag:1});"""
            return ModelResponse(tool_calls=[ToolCall(id='program', name='execute_code', arguments={'code':code})],
                                 usage={'input_tokens':100,'output_tokens':10})
    model = Model()
    task = catalog()[0]
    result = execute_run(factory,sample(),task,item,book,model=model)
    assert result['failure'] is None, result
    assert grade(task,result['parsed_answer'],expected(sample(),[task])['T1'],result['observed_refs'])['success']
    assert book.usage(item['run_id'])['business_calls'] == 6 and model.calls == 1
    with book.transaction() as db:
        events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events ORDER BY seq')]
    started = next(e['sandbox_id'] for e in events if e['type']=='sandbox.started')
    # A disabled preparation endpoint also cleans up its reservation before the cold start.
    failed = [e['sandbox_id'] for e in events if e['type']=='sandbox.prepare_failed']
    assert len(failed) <= 1 and started not in failed
    assert [e['sandbox_id'] for e in events if e['type']=='sandbox.cleaned'] == [*failed, started]
    if os.getenv('FMA_TEST_PREPARE_JS') == '1':
        assert not failed
        assert [e['sandbox_id'] for e in events if e['type']=='sandbox.prepared'] == [started]
    with factory() as session:
        state = session.execute(text('SELECT state FROM agent_checkpoints WHERE namespace=:name'),
                                {'name':'benchmark:'+result['plan_id']}).scalar_one()
        assert state['phase']=='terminal' and state['structured']==result['parsed_answer']
        assert set(state['capability_state']['tool_catalog']['loaded_tools']) == {'calculate','snapshot_read'}
        assert 'period' in state['capability_state']['ptc']['repairs']


@pytest.mark.parametrize('delivery', ['explicit', 'automatic', 'recovered', 'sdk'])
def test_program_final_result_reaches_sql_checkpoint_without_extra_model_call(factory, tmp_path, monkeypatch, delivery):
    from benchmarks.harness.runtime import execute_run
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.tasks import catalog
    from benchmarks.harness.evaluation import expected
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall
    from unit.benchmark.test_harness_benchmark import sample
    from sqlalchemy import text
    monkeypatch.setenv('FMA_BENCH_PROGRAM_COMPLETION', '1')
    monkeypatch.setenv('FMA_RESEARCH_BUDGET_CONFIG', json.dumps({'tokens': {'limit': 120000}, 'tool_calls': {'limit': 200},
        'execution_ms': {'limit': 600000}, 'recoveries': {'limit': 3}, 'cost_cny': {'limit': 0}}))
    book = ExperimentLedger(tmp_path / 'final.sqlite', cap=None, input_price=None, output_price=None)
    item = {'run_id': 'T1:1:ptc', 'task': 'T1', 'repeat': 1, 'mode': 'ptc'}
    book.start(item['run_id'], item)
    answer = expected(sample(), catalog())['T1']
    class Model:
        calls = 0
        def request_size(self, request):
            return len(json.dumps(request.messages).encode()) + 1000
        async def complete(self, request, context):
            self.calls += 1
            assert self.calls <= 2, 'final program result incorrectly required another model call'
            if self.calls == 1:
                call = ToolCall(id='load', name='tool_search', arguments={'query': 'snapshot_read'})
            else:
                code = "await tools.call('snapshot_read',{symbol:'600519.SH',dataset:'financials'},'read'); return {summary:JSON.stringify(input.answer),missing:[]};"
                if delivery == 'recovered':
                    code = code.replace('missing:[]', 'missing:[],debug:"private"')
                if delivery == 'sdk':
                    code = code.replace('{summary:JSON.stringify(input.answer),missing:[]}', 'tools.result(input.answer)')
                call = ToolCall(id='program', name='execute_code', arguments={
                    'code': code, 'tools': [], 'parameters': {'answer': answer}, 'final': delivery == 'explicit'})
            return ModelResponse(tool_calls=[call], usage={'input_tokens': 100, 'output_tokens': 10})
    model = Model()
    outcome = execute_run(factory, sample(), catalog()[0], item, book, model=model)
    assert outcome['failure'] is None, outcome
    assert outcome['parsed_answer'] == answer and model.calls == 2
    assert book.usage(item['run_id'])['business_calls'] == 1
    if delivery == 'recovered':
        with book.transaction() as db:
            events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events')]
        finished = next(e for e in events if e['type'] == 'sandbox.finished')
        assert finished['envelope_recovery']['code'] == 'result_contract_invalid'
        assert 'private' not in json.dumps(finished)
    with factory() as session:
        state = session.execute(text('SELECT state FROM agent_checkpoints WHERE namespace=:name'),
                                {'name': 'benchmark:' + outcome['plan_id']}).scalar_one()
        assert state['phase'] == 'terminal' and state['structured'] == answer
        assert state['completion_source']['tool'] == 'execute_code'
        assert state['usage'] == {'input_tokens': 200, 'output_tokens': 20}


@pytest.mark.parametrize('mode,priced,retry_first', [('direct', True, False), ('ptc', True, False),
    ('direct', False, False), ('ptc', False, False), ('direct', False, True), ('ptc', False, True)])
def test_application_entry_executes_frozen_tools_and_settles_usage(factory, tmp_path, mode, priced, retry_first, monkeypatch):
    from benchmarks.harness.runtime import execute_run
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.tasks import catalog
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall
    from unit.benchmark.test_harness_benchmark import sample
    from sqlalchemy import text

    monkeypatch.setenv('FMA_RESEARCH_BUDGET_CONFIG', json.dumps({'tokens': {'limit': 120000}, 'tool_calls': {'limit': 200},
        'execution_ms': {'limit': 600000}, 'recoveries': {'limit': 3}, 'cost_cny': {'limit': 30 if priced else 0}}))
    monkeypatch.setenv('MODEL_PRICE_STANDARD', '1')
    book = ExperimentLedger(tmp_path / 'experiment.sqlite', cap='30' if priced else None,
                            input_price='1' if priced else None, output_price='1' if priced else None)
    run_id = 'T1:1:' + mode
    item = {'run_id': run_id, 'task': 'T1', 'repeat': 1, 'mode': mode}
    book.start(run_id, item)

    class Model:
        calls = 0
        def request_size(self, request):
            return len(json.dumps(request.messages).encode()) + 1000
        async def complete(self, request, context):
            assert request.response_schema['properties']['task_id']['const'] == 'T1'
            self.calls += 1
            if retry_first and self.calls == 1:
                raise ConnectionError('synthetic transport interruption before stream')
            step = self.calls - int(retry_first)
            if step == 1:
                call = ToolCall(id='load', name='tool_search', arguments={'query': 'snapshot_read'})
            elif step == 2:
                if mode == 'direct':
                    call = ToolCall(id='read', name='snapshot_read', arguments={'symbol': '600519.SH', 'dataset': 'financials'})
                else:
                    code = "const v=await tools.mapLimit([0,1,2,3,4],async i=>await tools.call('snapshot_read',{symbol:'600519.SH',dataset:'financials'},'read'+i)); return {summary:JSON.stringify(v[0]),missing:[]};"
                    call = ToolCall(id='program', name='execute_code', arguments={'code': code, 'tools': ['snapshot_read']})
            else:
                content = json.dumps(request.messages, ensure_ascii=False)
                assert '121' in content and 'raw:one' in content, content[-2000:]
                return ModelResponse(content='{"observed":121}', usage={'input_tokens': 100, 'output_tokens': 10})
            return ModelResponse(tool_calls=[call], usage={'input_tokens': 100, 'output_tokens': 10})

    outcome = execute_run(factory, sample(), catalog()[0], item, book, model=Model())
    assert outcome['failure'] is None, json.dumps(outcome, ensure_ascii=False)
    assert outcome['parsed_answer'] == {'observed': 121}
    assert outcome['observed_refs'] == ['raw:one']
    assert outcome['ptc_used'] == (mode == 'ptc')
    if mode == 'ptc':
        with book.transaction() as db:
            events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events')]
        finished = next(e for e in events if e['type'] == 'sandbox.finished')
        assert finished['submit_ms'] >= 0 and finished['wait_ms'] > 0
        assert len(finished['business_timings']) == 5
        assert any(e['type'] == 'sandbox.cleaned' for e in events)
    assert book.usage(run_id)['tokens'] == (None if retry_first else 330)
    assert book.usage(run_id)['known_tokens'] == 330
    assert book.usage(run_id)['model_calls'] == 3 + int(retry_first)
    assert book.usage(run_id)['business_calls'] == (5 if mode == 'ptc' else 1)
    assert (book.usage(run_id)['cost_cny'] is None) == (not priced)
    with factory() as session:
        status = session.execute(text('SELECT state FROM agent_checkpoints WHERE namespace=:name'),
                                 {'name': 'benchmark:' + outcome['plan_id']}).scalar_one()
        assert status['status'] == 'completed'
        spent = session.execute(text("SELECT spent FROM budget_accounts WHERE plan_id=:id AND dimension='tokens'"),
                                {'id': outcome['plan_id']}).scalar_one()
        assert spent == 330


def test_cancelled_program_releases_real_docker_execution(tmp_path):
    from threading import Event, Timer
    from types import SimpleNamespace
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.sandbox import FrozenProgramRuntime
    from benchmarks.harness.tools import SnapshotTools
    from finance_multiagent.application import runtime as app
    from finance_multiagent.harness.ports.sandbox import Program
    from finance_multiagent.shared.errors import DomainError
    from unit.benchmark.test_harness_benchmark import sample

    book = ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('cancelled', {})
    stopped = Event()
    adapter = FrozenProgramRuntime({}, SnapshotTools(sample(), book, 'cancelled'), app.sandbox(),
                                   stopped.is_set, book, 'cancelled')
    timer = Timer(3, stopped.set)
    timer.start()
    try:
        with pytest.raises(DomainError) as error:
            adapter.execute(Program(code='while (true) {}', tools=['snapshot_read']),
                            SimpleNamespace(run=SimpleNamespace(allowed_tools=('snapshot_read',), denied_tools=())))
        assert error.value.code == 'cancelled'
        assert not adapter.active
        with book.transaction() as db:
            events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events')]
        started = next(event for event in events if event['type'] == 'sandbox.started')
        assert app.sandbox().inspect(started['sandbox_id']) is None
    finally:
        timer.cancel()
        adapter.cleanup()


@pytest.mark.parametrize('code,kind', [
    ('return undefinedVariable;', 'ReferenceError'),
    ('return {result:{}, debug:[], missing:[]};', 'ValidationError'),
    ('return {summary:{median_pe:12}, rows:[]};', 'ValidationError'),
])
def test_program_exception_has_diagnostic_and_is_cleaned_up(tmp_path, code, kind):
    from types import SimpleNamespace
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.sandbox import FrozenProgramRuntime
    from benchmarks.harness.tools import SnapshotTools
    from finance_multiagent.application import runtime as app
    from finance_multiagent.harness.ports.sandbox import Program
    from finance_multiagent.shared.errors import DomainError
    from unit.benchmark.test_harness_benchmark import sample
    book = ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('error', {})
    adapter = FrozenProgramRuntime({}, SnapshotTools(sample(), book, 'error'), app.sandbox(),
                                   lambda: False, book, 'error')
    with pytest.raises(DomainError) as caught:
        adapter.execute(Program(code=code, tools=['snapshot_read']),
                        SimpleNamespace(run=SimpleNamespace(allowed_tools=('snapshot_read',), denied_tools=())))
    assert caught.value.code == 'sandbox_program_failed'
    assert caught.value.details['kind'] == kind
    if kind == 'ReferenceError':
        assert caught.value.details['line'] == 2
    else:
        assert caught.value.details['code'] == 'result_contract_invalid'
        assert caught.value.details['issues']
    assert not adapter.active
