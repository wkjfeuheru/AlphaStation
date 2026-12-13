"""Opt-in program delivery must retain the engine's durable completion boundary."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from finance_multiagent.harness.core.contracts import ModelResponse, ToolResult, RuntimeContext, RunContext
from finance_multiagent.harness.core.engine import AgentEngine
from support.native_fixtures import MemoryCheckpoints, ScriptedModel

SCHEMA = {'type': 'object', 'properties': {'value': {'type': 'integer'}},
          'required': ['value'], 'additionalProperties': False}


def test_research_delivery_repairs_only_declared_metadata_and_verifies_each_symbol():
    from finance_multiagent.harness.capabilities.ptc.delivery import assemble
    from benchmarks.harness.tasks import answer_schema, catalog
    task = catalog()[0]
    schema = answer_schema(task)
    refs = {s: {s + '.read'} for s in task['symbols']}
    rows = [dict(symbol=s, metrics={k:1 for k in task['metrics']}, missing=[]) for s in task['symbols']]
    value = dict(rows=rows, ranking=[], selected=[], summary={}, _diag={'ignored':True})
    result, changes = assemble(json.dumps(value), schema, refs)
    nested = {'summary': json.dumps(value), 'missing': []}
    unwrapped, repairs = assemble(json.dumps(nested), schema, refs)
    assert unwrapped == result and 'unwrapped_envelope' in repairs
    for invalid in [dict(nested, missing=['incomplete']), dict(nested, other=1),
                    dict(nested,summary=json.dumps(nested))]:
        with pytest.raises(ValueError):
            assemble(json.dumps(invalid), schema, refs)
    assert [r['symbol'] for r in result['rows']] == sorted(task['symbols'])
    assert all(r['period']==task['period'] and r['source_refs']==[r['symbol']+'.read'] for r in result['rows'])
    assert '_diag' not in result and result['task_id']==task['id'] and changes
    for bad in [dict(value, extra=True),dict(value,task_id='T2'),
                dict(value,rows=[rows[0],rows[0],rows[1]])]:
        with pytest.raises(ValueError):
            assemble(json.dumps(bad),schema,refs)
    for patch in [{'period':'2020'}, {'source_refs':['invented']}, {'metrics':{}}, {'source_refs':[]}]:
        with pytest.raises(ValueError):
            assemble(json.dumps(dict(value,rows=[{**rows[0],**patch},*rows[1:]])),schema,refs)
    with pytest.raises(ValueError):
        assemble(json.dumps(value),schema,{})
    with pytest.raises(ValueError):
        assemble('{"rows": [],'+json.dumps(value)[1:],schema,refs)


def test_research_finishing_rechecks_grants_and_evidence_after_checkpoint():
    from finance_multiagent.harness.capabilities.ptc.delivery import verify_delivery
    run = SimpleNamespace(allowed_tools=['execute_code','snapshot_read'], denied_tools=[])
    context = SimpleNamespace(run=run)
    row = {'symbol':'A','source_refs':['source']}
    state = {'completion_source':{'tool':'execute_code'}, 'structured':{'rows':[row]},
             'capability_state':{'ptc':{'references':{'A':['source']}, 'contracts':{'snapshot_read':'v1'}}}}
    spec = SimpleNamespace(name='snapshot_read', fingerprint='v1')
    assert verify_delivery(state, context, [spec]) is None
    run.denied_tools.append('snapshot_read')
    assert verify_delivery(state, context, [spec])[0] == 'partial'
    run.denied_tools.clear()
    assert verify_delivery(state, context, [])[0] == 'partial'
    row['source_refs'] = ['other']
    assert verify_delivery(state, context, [spec])[0] == 'partial'


def test_research_delivery_reports_missing_inconsistency_without_filling_metrics():
    from benchmarks.harness.tasks import answer_schema, catalog
    from finance_multiagent.harness.capabilities.ptc.delivery import ResearchCapture
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    task = catalog()[4]
    references = {s: {'observed'} for s in task['symbols']}
    rows = [{'symbol':s,'metrics':dict.fromkeys(task['metrics'],1),'missing':[]} for s in task['symbols']]
    def execute(*_):
        return ResearchCapture({'summary':json.dumps(dict(rows=rows,ranking=[],selected=[],summary={}))},
                               references,{'snapshot_read':'v1'})
    program = PTCMiddleware(SimpleNamespace(execute=execute,research_task=task),completion_schema=answer_schema(task))
    for value, missing in [(None,[]),(1,['rank_change:invalid_denominator']),(None,['rank_change']),
                           (None,['unknown:not_applicable']),(None,['rank_change:made_up'])]:
        rows[0]['metrics']['rank_change'] = value
        rows[0]['missing'] = missing
        outcome = program.execute({'code':'return {};'},None)
        assert outcome.error == 'program_result_invalid' and outcome.completion is None
        assert 'missing' in outcome.content['message']
    rows[0]['missing'] = ['rank_change:not_applicable']
    assert program.execute({'code':'return {};'},None).completion is not None


def setup(*, name='execute_code', value=None, enabled=True, checks=(), batch=False, store=None, status='ok'):
    calls = [{'id': 'program', 'name': name, 'arguments': {'final': True}}]
    if batch:
        calls.append({'id': 'other', 'name': 'read', 'arguments': {}})
    model = ScriptedModel(responses=[ModelResponse(tool_calls=calls, usage={'input_tokens': 10, 'output_tokens': 5}),
                                    ModelResponse(content='fallback')])
    executed = []
    class Dispatcher:
        async def describe(self, *_):
            return []
        async def execute(self, call, context):
            executed.append(call.id)
            return ToolResult(status=status, content={'summary': '{}'}, completion=value or {'value': 7}) if call.id == 'program' else ToolResult(content='read')
    checkpoints = store or MemoryCheckpoints()
    engine = AgentEngine(model=model, dispatcher=Dispatcher(), checkpoints=checkpoints,
                         response_schema=SCHEMA, completion_tools=frozenset({'execute_code'}) if enabled else frozenset(),
                         completion_checks=checks)
    context = RuntimeContext(RunContext('w', 'u', 'run', 'program-completion', 'main'))
    return engine, context, model, executed, checkpoints


def test_valid_program_completion_uses_checks_and_no_second_model_call():
    checked = []
    async def check(state, _):
        checked.append(state['structured'])
    engine, context, model, executed, store = setup(checks=[check])
    result = asyncio.run(engine.run(context))
    assert result.status == 'completed' and result.structured == {'value': 7}
    assert json.loads(result.answer) == {'value': 7}
    assert checked == [{'value': 7}] and executed == ['program'] and len(model.requests) == 1
    assert result.usage == {'input_tokens': 10, 'output_tokens': 5}
    assert store.rows[context.run.namespace]['messages'][-1]['role'] == 'tool'


@pytest.mark.parametrize('kwargs', [{'enabled': False}, {'name': 'untrusted'}, {'value': {'value': 'wrong'}},
                                    {'batch': True}, {'status': 'error'}])
def test_unacceptable_completion_returns_to_loop_without_skipping_pending_tools(kwargs):
    engine, context, model, executed, _ = setup(**kwargs)
    result = asyncio.run(engine.run(context))
    assert result.answer == 'fallback' and len(model.requests) == 2
    assert executed == (['program', 'other'] if kwargs.get('batch') else ['program'])


def test_completion_check_can_reject_program_result():
    async def reject(*_):
        return 'partial', 'evidence_missing'
    engine, context, model, _, _ = setup(checks=[reject])
    result = asyncio.run(engine.run(context))
    assert (result.status, result.reason) == ('partial', 'evidence_missing')
    assert len(model.requests) == 1


def test_finishing_checkpoint_resume_does_not_repeat_program():
    class CrashStore(MemoryCheckpoints):
        crash = True
        async def commit(self, namespace, state, revision):
            next_revision = await super().commit(namespace, state, revision)
            if state['phase'] == 'finishing' and self.crash:
                self.crash = False
                raise RuntimeError('simulated crash after durable result')
            return next_revision
    engine, context, model, executed, _ = setup(store=CrashStore())
    with pytest.raises(RuntimeError, match='simulated crash'):
        asyncio.run(engine.run(context))
    result = asyncio.run(engine.run(context, resume=True))
    assert result.structured == {'value': 7}
    assert len(model.requests) == 1 and executed == ['program']


def test_restored_program_completion_revalidates_current_schema():
    engine, context, model, executed, store = setup()
    asyncio.run(engine.run(context))
    state = store.rows[context.run.namespace]
    state.update(phase='finishing', status='running')
    engine.response_schema = {'type': 'object', 'required': ['different']}
    result = asyncio.run(engine.run(context, resume=True))
    assert result.status == 'partial' and result.reason == 'program_result_invalid'
    assert executed == ['program'] and len(model.requests) == 1


def test_steering_arriving_during_program_is_not_skipped_by_direct_delivery():
    engine, context, model, executed, _ = setup()
    delivered = []
    def inputs():
        if executed and not delivered:
            delivered.append(True)
            return [{'role': 'user', 'id': 'steer', 'content': 'Change the task'}]
        return []
    engine.input_source = inputs
    result = asyncio.run(engine.run(context))
    assert result.answer == 'fallback'
    assert any(m.get('id') == 'steer' for m in model.requests[-1].messages)


def test_cancellation_wins_over_program_completion():
    from dataclasses import replace
    engine, context, model, executed, _ = setup()
    result = asyncio.run(engine.run(replace(context, cancelled=lambda: bool(executed))))
    assert result.status == 'cancelled' and len(model.requests) == 1


@pytest.mark.parametrize('summary', ['{"value":7}', '{"value":7,"value":8}', '{"value":NaN}', '{"value":1e999}', '{"value":"wrong"}'])
def test_ptc_validates_final_json_without_rewriting(summary):
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    seen = []
    runtime = SimpleNamespace(execute=lambda request, _: seen.append(request.model_dump()) or {'summary': summary})
    capability = PTCMiddleware(runtime, completion_schema=SCHEMA)
    result = capability.execute({'code': 'return {};', 'final': True}, None)
    assert 'final' not in seen[0]
    if summary == '{"value":7}':
        assert result.completion == {'value': 7}
    else:
        assert result.status == 'error' and result.completion is None


@pytest.mark.parametrize('flag', [{}, {'final': False}])
def test_complete_schema_result_does_not_need_a_second_submission(flag):
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    runtime = SimpleNamespace(execute=lambda *_: {'summary': '{"value":7}'})
    capability = PTCMiddleware(runtime, completion_schema=SCHEMA)
    assert capability.execute({'code': 'return {};', **flag}, None).completion == {'value': 7}


@pytest.mark.parametrize('value', [
    {'summary': '{}'}, {'summary': '{"value":7}', 'needs_planning': True},
    {'summary': '{"value":7}', 'missing': ['evidence']},
])
def test_incomplete_result_remains_an_observation(value):
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    capability = PTCMiddleware(SimpleNamespace(execute=lambda *_: value), completion_schema=SCHEMA)
    assert capability.execute({'code': 'return {};'}, None) == value


def test_explicit_invalid_submission_preserves_computation_for_format_repair():
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    value = {'summary': '{"value":"7"}'}
    capability = PTCMiddleware(SimpleNamespace(execute=lambda *_: value), completion_schema=SCHEMA)
    result = capability.execute({'code': 'return {};', 'final': True}, None)
    assert result.content['computed_result'] == value


@pytest.mark.parametrize('role,schema,ptc', [('subagent', SCHEMA, True), ('main', None, True), ('main', SCHEMA, False)])
def test_factory_rejects_unsupported_direct_delivery_configuration(role, schema, ptc):
    from finance_multiagent.harness.factory import build_engine
    profile = SimpleNamespace(ptc=ptc, planning='off', skills=False, memory='off', delegate=False)
    with pytest.raises(ValueError, match='program completion'):
        build_engine(model=None, tools=[], gateway=None, checkpoints=None, prompt='', profile=profile,
                     role=role, output_schema=schema, ptc_runtime=SimpleNamespace(), program_completion=True)


def test_factory_keeps_program_delivery_disabled_by_default():
    from finance_multiagent.harness.factory import build_engine
    profile = SimpleNamespace(ptc=True, planning='off', skills=False, memory='off', delegate=False)
    engine = build_engine(model=None, tools=[], gateway=None, checkpoints=None, prompt='', profile=profile,
                          output_schema=SCHEMA, ptc_runtime=SimpleNamespace())
    assert not engine.completion_tools
    ptc = next(m for m in engine.middleware if m.name == 'ptc')
    assert 'final' not in ptc.tools[0].schema['properties']
