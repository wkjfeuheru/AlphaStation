import json
import os
from copy import deepcopy

import pytest
from integration.research.test_source_rights import source

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated database required')


def completed_child(factory, planned, monkeypatch):
    from integration.research.test_s3_subagents import seed
    from finance_multiagent.application.research import branches, delegation, subagent_worker
    owner = seed(factory, planned)
    with factory() as s:
        delegation.dispatch(s, owner, {'task_key': 'alpha', 'role_id': 'financial_analyst',
            'base_version': 2, 'task_grant': {'tools': [], 'skills': []}}, request_id='alpha')
        work, = branches.claim(s, planned, capacity=1)
        s.commit()
    monkeypatch.setattr(subagent_worker, 'run_agent', lambda **kw: (
        json.dumps({'summary': '净利润增长，但币种尚未核实。', 'missing': ['币种未知']}), {}, None))
    branches.dispatch(work)
    return owner, work


def test_projection_preserves_durable_observation_and_reuses_readable_snapshot(factory, planned, monkeypatch):
    from sqlalchemy import select
    from finance_multiagent.application.research import orchestration, root_state
    from finance_multiagent.application.research.result_context import task_views
    from finance_multiagent.application.workspaces.execution import for_owner
    from finance_multiagent.infrastructure.persistence.models.models import Artifact, TaskRun
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits
    from finance_multiagent.shared.serialization import digest
    owner, child = completed_child(factory, planned, monkeypatch)
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        before = deepcopy(orchestration.observations(s, plan))
        saved = deepcopy(s.get(TaskRun, child['run_id']).output_ports)
        first = task_views(s, plan, before['tasks'], ResultLimits())
        s.commit()
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        after = orchestration.observations(s, plan)
        second = task_views(s, plan, after['tasks'], ResultLimits())
        assert digest(before) == digest(after)
        assert first == second
        assert s.get(TaskRun, child['run_id']).output_ports == saved
        snapshots = list(s.scalars(select(Artifact).where(Artifact.task_run_id == child['run_id'])))
        assert len(snapshots) == 1
        reference = next(c['result']['result_ref'] for c in first if c.get('result'))
        s.commit()
    service = for_owner(owner)
    # Use the same scoped reference reader as the ordinary read tool.
    from finance_multiagent.application.workspaces.materials import read_reference
    with factory() as s:
        execution = service.context.guard(s)
        value = read_reference(s, service.context, execution, reference)
        assert json.loads(value['text']) == saved


def test_rejected_child_result_never_becomes_success(factory, planned, monkeypatch):
    from integration.research.test_s3_subagents import seed
    from finance_multiagent.application.research import branches, delegation, subagent_worker
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    owner = seed(factory, planned)
    with factory() as s:
        delegation.dispatch(s, owner, {'task_key': 'alpha', 'role_id': 'financial_analyst',
            'base_version': 2, 'task_grant': {'tools': [], 'skills': []}}, request_id='alpha')
        work, = branches.claim(s, planned, capacity=1)
        s.commit()
    monkeypatch.setattr(subagent_worker, 'run_agent', lambda **kw: (
        json.dumps({'summary': 'ok', 'missing': ['x' * 100000]}), {}, None))
    branches.dispatch(work)
    with factory() as s:
        run = s.get(TaskRun, work['run_id'])
        assert run.status == 'failed' and run.output_ports is None
        assert run.error == 'subagent_result_limit'


def test_snapshot_read_and_projection_recheck_revoked_output_sources(factory, planned, monkeypatch, source):
    from finance_multiagent.application.research import orchestration, root_state
    from finance_multiagent.application.research.result_context import task_views
    from finance_multiagent.application.workspaces.execution import for_owner
    from finance_multiagent.application.workspaces.materials import read_reference
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits
    from finance_multiagent.shared.errors import DomainError
    owner, child = completed_child(factory, planned, monkeypatch)
    grant, call, _ = source
    with factory() as s:
        grant(s)
        s.commit()
        receipt = call(s)['provenance_id']
        run = s.get(TaskRun, child['run_id'])
        run.output_ports = {'result': {**run.output_ports['result'], 'provenance_ids': [receipt]}}
        s.commit()
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        cards = task_views(s, plan, orchestration.observations(s, plan)['tasks'], ResultLimits())
        reference = next(c['result']['result_ref'] for c in cards if c.get('result'))
        s.commit()
    with factory() as s:
        grant(s, 1, read=False, export=False)
        s.commit()
    service = for_owner(owner)
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        cards = task_views(s, plan, orchestration.observations(s, plan)['tasks'], ResultLimits())
        card = next(c['result'] for c in cards if c.get('result'))
        assert card['availability'] == 'restricted' and 'result_ref' not in card
        with pytest.raises(DomainError):
            read_reference(s, service.context, service.context.guard(s), reference)


def test_concurrent_snapshot_requests_publish_one_artifact(factory, planned, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import select
    from finance_multiagent.application.research import orchestration, root_state
    from finance_multiagent.application.research.result_context import task_views
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits
    owner, child = completed_child(factory, planned, monkeypatch)
    ready = Barrier(2, timeout=10)
    def project():
        ready.wait()
        with factory() as s:
            plan, _ = root_state.guard(s, owner)
            cards = task_views(s, plan, orchestration.observations(s, plan)['tasks'], ResultLimits())
            s.commit()
            return cards
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(project) for _ in range(2)]
        first, second = [future.result(timeout=20) for future in futures]
    assert first == second
    with factory() as s:
        assert len(list(s.scalars(select(Artifact).where(Artifact.task_run_id == child['run_id'])))) == 1


@pytest.mark.parametrize('window', [65536, 5200])
def test_old_checkpoint_input_uses_current_projection_and_preserves_exact_constraints(factory, planned, monkeypatch, window):
    import asyncio
    from finance_multiagent.application.research import context, root_state, orchestration
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.core.contracts import ModelRequest
    from finance_multiagent.harness.capabilities.context.middleware import ContextFragment
    owner, child = completed_child(factory, planned, monkeypatch)
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        run = s.get(TaskRun, child['run_id'])
        run.output_ports = {'result': {'summary': '旧版冗长过程' * 10000, 'missing': ['币种未知']}}
        contract = deepcopy(plan.orchestration['research_contract'])
        contract['narrative_summary'] = '背景' * 1000
        contract['exact_constraints'] = [{'field': '增长率', 'operator': 'gte', 'values': ['5'], 'unit': '%'}]
        plan.orchestration = {**plan.orchestration, 'research_contract': contract}
        initial = {'objective': '增长率至少 5%', 'version': 2, 'capabilities': {},
                   'observations': orchestration.observations(s, plan)}
        s.commit()
    messages = [{'role': 'user', 'content': json.dumps(initial, ensure_ascii=False)}]
    saved = deepcopy(messages)
    async def terminal(request):
        return request
    token = ROOT_OWNER.set(owner)
    monkeypatch.setenv('FMA_S5_CONTEXT_LIMIT', str(window))
    try:
        request = ModelRequest(messages, [], max_output_tokens=512, fragments=(
            ContextFragment('optional', 'memory', '背景' * 100000, required=False),))
        result = asyncio.run(context.middleware().wrap_model_call(request, terminal))
    finally:
        ROOT_OWNER.reset(token)
    text = json.dumps(result.messages, ensure_ascii=False)
    assert len(text) < 15000 and '旧版冗长过程' not in text
    assert '增长率' in text and 'gte' in text and '5' in text
    assert result.max_output_tokens == 512 and messages == saved
    with factory() as s:
        assert s.get(TaskRun, child['run_id']).output_ports['result']['summary'] == '旧版冗长过程' * 10000


@pytest.mark.parametrize('phase', ['terminal', 'finishing'])
def test_preupgrade_completed_inference_is_not_regenerated_or_rejected(factory, planned, monkeypatch, phase):
    import asyncio
    from integration.research.test_s3_subagents import seed
    from finance_multiagent.application import runtime
    from finance_multiagent.application.research import branches, delegation, root_state
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    owner = seed(factory, planned)
    with factory() as s:
        plan, _ = root_state.guard(s, owner)
        workspace, user = str(plan.workspace_id), str(plan.root_spec['initiator_id'])
        delegation.dispatch(s, owner, {'task_key': 'alpha', 'role_id': 'financial_analyst',
            'base_version': 2, 'task_grant': {'tools': [], 'skills': []}}, request_id='alpha')
        work, = branches.claim(s, planned, capacity=1)
        s.commit()
    namespace = f"subagent:{work['task_id']}:v1"
    value = {'summary': '旧版合法摘要' * 700, 'missing': ['原有缺口']}
    answer = json.dumps(value, ensure_ascii=False)
    state = {'revision': 0, 'engine_version': 'loop.v1', 'phase': phase,
             'status': 'completed' if phase == 'terminal' else 'running',
             'identity': {'workspace_id': workspace, 'user_id': user, 'namespace': namespace},
             'messages': [{'role': 'user', 'content': '任务'}, {'role': 'assistant', 'content': answer}],
             'answer': answer, 'structured': value, 'capability_state': {}, 'pending': [],
             'model_calls': 1, 'tool_calls': 0, 'usage': {'input_tokens': 10, 'output_tokens': 20}}
    asyncio.run(runtime.checkpointer().commit(namespace, state, 0))
    class NoMoreInference:
        async def complete(self, request, context):
            raise AssertionError('completed inference must not be repeated')
    monkeypatch.setattr(runtime, 'chat_model', lambda *args, **kwargs: NoMoreInference())
    branches.dispatch(work)
    with factory() as s:
        run = s.get(TaskRun, work['run_id'])
        assert run.status == 'succeeded', run.error
        assert run.output_ports['result']['summary'] == value['summary']
