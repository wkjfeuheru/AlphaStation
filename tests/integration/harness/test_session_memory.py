import os
from uuid import uuid4

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated database required')


def scope(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import Plan, Workspace
    with factory() as s:
        plan = s.get(Plan, planned)
        return plan.workspace_id, s.get(Workspace, plan.workspace_id).owner_id


def test_transactional_capture_archive_and_replay(factory, planned, tmp_path, monkeypatch):
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    ws, actor = scope(factory, planned)
    monkeypatch.setenv('FMA_SESSION_LOG_ENABLED', '1')
    key = uuid4()
    with factory() as s:
        logs.append(s, workspace=ws, stream=planned, event_id=key, kind='user.message',
                    payload={'content': '记住这个方法'}, actor=actor, plan_id=planned)
        s.rollback()
    with factory() as s:
        assert logs.entries(s, planned) == []
        for _ in range(2):
            logs.append(s, workspace=ws, stream=planned, event_id=key, kind='user.message',
                        payload={'content': '记住这个方法'}, actor=actor, plan_id=planned)
        s.commit()
    store = FileSessionLogs(tmp_path)
    assert logs.archive_one(factory, store)
    with factory() as s:
        result = logs.read(s, store, planned)
        assert len(result) == 1 and result[0]['payload']['content'] == '记住这个方法'
    assert not logs.archive_one(factory, store)


def test_memory_confirmation_survives_plan_end_and_is_idempotent(factory, planned, monkeypatch):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    ws, actor = scope(factory, planned)
    value = {'text':'比较前核对会计口径','situation':'公司比较','action':'核对口径','outcome':'消除不可比项',
             'conditions':'同期间','source_event_ids':[str(uuid4())], 'evidence_status':'unverified'}
    with factory() as s:
        from finance_multiagent.infrastructure.persistence import session_logs as logs
        logs.append(s, workspace=ws, stream=planned, event_id=uuid4(), kind='user.message', payload={}, actor=actor)
        row = memory.propose(s, workspace=ws, actor=actor, source=uuid4(), stream=planned,
                             value=value, status='pending', confidence=.8, origin='intent')
        ident = row.id
        s.get(Plan, planned).execution_status = 'SUCCEEDED'
        s.commit()
    with factory() as s:
        result = memory.decide(s, ident, actor, version=1, decision='reject')
        assert result.status == 'rejected'
        s.commit()
    with factory() as s:
        assert memory.decide(s, ident, actor, version=1, decision='reject').status == 'rejected'
        duplicate = memory.propose(s, workspace=ws, actor=actor, source=uuid4(), stream=planned,
                                  value=value, status='accepted', confidence=1, origin='distillation')
        assert duplicate.id != ident and duplicate.status == 'suppressed'
        s.commit()


@pytest.mark.parametrize('outcome', ['SUCCEEDED', 'FAILED', 'CANCELLED'])
def test_all_terminal_outcomes_schedule_the_same_pipeline(factory, planned, monkeypatch, outcome):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    ws, actor = scope(factory, planned)
    monkeypatch.setenv('FMA_MEMORY_GENERATION', '1')
    with factory() as s:
        s.get(Plan, planned).execution_status = outcome
        logs.append(s, workspace=ws, stream=planned, event_id=uuid4(), kind='plan.'+outcome.lower(),
                    payload={'execution_status':outcome}, actor=actor, plan_id=planned)
        memory.schedule(s, planned)
        memory.schedule(s, planned)
        s.commit()
        job_id=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.stream_id==planned))
        jobs = list(s.scalars(select(MemoryGenerationJob).where(MemoryGenerationJob.stream_id==planned)))
        assert len(jobs) == 1 and jobs[0].kind == 'distillation'


@pytest.mark.parametrize('kind', ['intent','distillation'])
def test_generation_uses_archived_events_and_checkpoints_candidates(factory, planned, tmp_path, monkeypatch, kind):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.application.workspaces import memory_worker
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate, MemoryGenerationJob
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    ws, actor = scope(factory, planned)
    monkeypatch.setenv('FMA_MEMORY_GENERATION','1')
    source = uuid4()
    with factory() as s:
        s.get(Plan, planned).execution_status = 'FAILED'
        logs.append(s, workspace=ws, stream=planned, event_id=source,
            kind='plan.created' if kind=='intent' else 'plan.failed',
            payload={'user_input':{'question':'这个方法以后应该有用'}, 'error':'口径不一致'}, actor=actor, plan_id=planned)
        memory.schedule(s, planned)
        s.commit()
    store = FileSessionLogs(tmp_path)
    with factory() as s:
        job_id=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.stream_id==planned))
    while logs.archive_one(factory,store):
        pass
    def model(job, schema, system, values):
        assert any(str(source)==e['event_id'] for e in values['events'])
        item={'kind':'experience','confidence':.94,'text':'比较前统一口径','situation':'公司比较','action':'核对口径','outcome':'发现差异',
              'conditions':'同期间','source_event_ids':[str(source)],'evidence_status':'unverified'}
        if kind=='intent':
            return {'detected':True,'confidence':.8,'explicit':False,'ambiguous':False,'denied':False,
                    'candidates':[item],'reason':'用户表达未来复用但未明确保存'}
        return {'candidates':[item], 'reason':'可复用的口径检查'}
    assert memory_worker.run_one(factory,store,model,job_id=job_id)
    with factory() as s:
        row=s.scalar(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws))
        assert row.status == ('pending' if kind=='intent' else 'accepted')
        assert row.content['evidence_status']=='unverified'
        job=s.scalar(select(MemoryGenerationJob).where(MemoryGenerationJob.stream_id==planned))
        assert job.status=='completed' and job.calls==1
    assert not memory_worker.run_one(factory,store,model,job_id=job_id)


def test_api_decision_requires_owner_and_current_version(factory, planned):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.shared.errors import DomainError
    ws, actor=scope(factory,planned)
    event=uuid4()
    value={'text':'记住期间核验','situation':'财务分析','action':'核验','outcome':'待验证','conditions':'同期间',
           'source_event_ids':[str(event)],'evidence_status':'unverified'}
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=event,kind='user.message',payload={'content':'记住期间核验'},actor=actor)
        row=memory.propose(s,workspace=ws,actor=actor,source=event,stream=planned,value=value,status='pending',confidence=.7,origin='intent')
        ident=row.id
        s.commit()
    with factory() as s:
        with pytest.raises(DomainError):
            memory.decide(s,ident,uuid4(),version=1,decision='accept')
    with factory() as s:
        with pytest.raises(DomainError):
            memory.decide(s,ident,actor,version=2,decision='accept')
    with factory() as s:
        row=memory.decide(s,ident,actor,version=1,decision='accept',content='先核对年度与累计口径')
        assert row.status=='accepted' and row.content['evidence_status']=='user_provided'
        s.commit()


def test_ambiguous_intent_without_candidate_requires_user_content(factory, planned, tmp_path, monkeypatch):
    from finance_multiagent.application.workspaces import memory_generation as memory, memory_worker
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate, MemoryGenerationJob
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from finance_multiagent.shared.errors import DomainError
    ws, actor=scope(factory,planned)
    event=uuid4()
    monkeypatch.setenv('FMA_MEMORY_GENERATION','1')
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=event,kind='plan.created',
                    payload={'user_input':{'question':'把刚才那个记住'}},actor=actor,plan_id=planned)
        memory.schedule(s,planned)
        s.commit()
        job_id=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id==event))
    storage=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,storage):
        pass
    memory_worker.run_one(factory,storage,lambda *a: {'detected':True,'confidence':.7,'explicit':True,
        'ambiguous':True,'denied':False,'candidates':[],'reason':'不知道刚才那个指什么'},job_id=job_id)
    with factory() as s:
        row=s.scalar(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws))
        assert row is not None and row.status=='pending' and row.content['requires_edit']
        with pytest.raises(DomainError):
            memory.decide(s,row.id,actor,version=1,decision='accept')


def test_concurrent_archive_workers_publish_each_event_once(factory, planned, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    ws,actor=scope(factory,planned)
    with factory() as s:
        for n in range(130):
            logs.append(s,workspace=ws,stream=planned,event_id=uuid4(),kind='tool.result',payload={'n':n},actor=actor)
        s.commit()
    storage=FileSessionLogs(tmp_path)
    def work():
        while logs.archive_one(factory,storage):
            pass
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(work) for _ in range(3)]
        for f in futures:f.result(timeout=25)
    with factory() as s:
        values=logs.read(s,storage,planned)
        assert [e['payload']['n'] for e in values]==list(range(130))


def test_archive_failure_is_visible_and_does_not_block_other_streams(factory, planned, tmp_path):
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import SessionLogStream
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    ws, actor=scope(factory,planned)
    good=uuid4()
    with factory() as s:
        for stream in (planned,good):
            logs.append(s,workspace=ws,stream=stream,event_id=uuid4(),kind='user.message',payload={},actor=actor)
        s.commit()
    class PartialStore(FileSessionLogs):
        def write(self,workspace,stream,values):
            if stream==str(planned):raise OSError('do not expose paths or credentials')
            return super().write(workspace,stream,values)
    storage=PartialStore(tmp_path)
    logs.archive_one(factory,storage)
    assert logs.archive_one(factory,storage)
    with factory() as s:
        failed=s.get(SessionLogStream,planned)
        assert failed.error=='OSError' and failed.archived_seq==0 and failed.retry_after is not None
        assert len(logs.read(s,storage,good))==1


def test_intent_refusal_cannot_be_bypassed_by_different_evidence_in_same_run(factory,planned):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    ws,actor=scope(factory,planned)
    user,result=uuid4(),uuid4()
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=user,kind='turn.steer_received',payload={'content':'不要记住本次经验'},actor=actor,plan_id=planned)
        logs.append(s,workspace=ws,stream=planned,event_id=result,kind='tool.result',payload={'content':'期间不一致'},actor=actor,plan_id=planned)
        value={'text':'不保存本次经验','situation':'','action':'','outcome':'','conditions':'',
               'source_event_ids':[str(user)],'evidence_status':'user_provided'}
        memory.propose(s,workspace=ws,actor=actor,source=user,stream=planned,value=value,status='rejected',confidence=1,origin='intent')
        value={**value,'text':'再次比较前核对期间','source_event_ids':[str(result)]}
        row=memory.propose(s,workspace=ws,actor=actor,source=result,stream=planned,value=value,status='accepted',confidence=1,origin='distillation')
        assert row.status=='suppressed'


def test_job_retry_preserves_checkpoint_and_spending(factory,planned):
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.errors import DomainError
    ws,actor=scope(factory,planned)
    source,ident=uuid4(),uuid4()
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=source,kind='user.message',payload={},actor=actor)
        s.add(MemoryGenerationJob(id=ident,workspace_id=ws,actor_id=actor,stream_id=planned,source_id=source,
            kind='intent',status='failed',progress={'cursor':1},attempts=2,calls=2,input_bytes=800,
            available_at=now(),created_at=now(),error='TimeoutError'))
        s.commit()
    with factory() as s:
        with pytest.raises(DomainError):memory.retry(s,ident,uuid4(),attempts=2)
    with factory() as s:
        row=memory.retry(s,ident,actor,attempts=2)
        assert row.status=='pending' and row.progress=={'cursor':1} and row.calls==2 and row.input_bytes==800
        assert memory.retry(s,ident,actor,attempts=2).id==row.id
        s.commit()


def test_expired_confirmation_is_not_implicit_consent(factory,planned):
    from datetime import timedelta
    from finance_multiagent.application.workspaces import memory_generation as memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
    from finance_multiagent.shared.clock import now
    ws,actor=scope(factory,planned)
    source=uuid4()
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=source,kind='user.message',payload={},actor=actor)
        value={'text':'超期仍不能自动保存','situation':'','action':'','outcome':'','conditions':'',
               'source_event_ids':[str(source)],'evidence_status':'unverified'}
        row=memory.propose(s,workspace=ws,actor=actor,source=source,stream=planned,value=value,
                           status='pending',confidence=.5,origin='intent')
        row.expires_at=now()-timedelta(seconds=1)
        s.flush()
        memory.publish_ready(s)
        assert row.status=='expired' and s.get(PendingAction,row.id).status=='cancelled'
        assert row.publication_id is None
        s.rollback()


def test_background_job_budget_is_atomic_across_workers(factory,planned,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.errors import DomainError
    ws,actor=scope(factory,planned)
    jobs=[uuid4(),uuid4()]
    with factory() as s:
        for ident in jobs:
            source=uuid4()
            logs.append(s,workspace=ws,stream=planned,event_id=source,kind='user.message',payload={},actor=actor)
            s.add(MemoryGenerationJob(id=ident,workspace_id=ws,actor_id=actor,stream_id=planned,source_id=source,
                kind='intent',status='pending',progress={},attempts=0,calls=0,input_bytes=0,available_at=now(),created_at=now()))
        s.commit()
    monkeypatch.setattr(budget,'require_tier',lambda _: {'model_name':'fixture','price_per_mtok':'1000'})
    def reserve(ident):
        meter=budget.ModelBudget(ws,'memory.intent',job_id=ident)
        meter.background_limits={'job_cost':'1','daily_cost':'.3'}
        call=uuid4()
        try:
            meter.reserve(call,'standard',100,100)
            return meter,call
        except DomainError as e:
            assert e.code=='memory_budget_exceeded'
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(reserve,jobs))
    winners=[r for r in results if r]
    assert len(winners)==1
    meter,call=winners[0]
    meter.mark_unknown(call)
    meter.settle(call,10,20,1)
    meter.settle(call,10,20,1)
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    with factory() as s:
        rows=list(s.scalars(select(CostLedger).where(CostLedger.workspace_id==ws)))
        assert len(rows)==1 and float(rows[0].cost_cny)==.03


def test_revocation_during_inference_prevents_candidate_creation(factory,planned,tmp_path,monkeypatch):
    from finance_multiagent.application.workspaces import memory_generation as memory,memory_worker
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob,MemoryCandidate
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    ws,actor=scope(factory,planned)
    source=uuid4()
    monkeypatch.setenv('FMA_MEMORY_GENERATION','1')
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=source,kind='plan.created',payload={'user_input':{'content':'记住核验口径'}},actor=actor)
        memory.schedule(s,planned);s.commit()
        ident=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id==source))
    storage=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,storage):pass
    def model(*args):
        monkeypatch.setattr(memory.memory,'_workspace',lambda *args:False)
        return {'detected':True,'confidence':1,'explicit':True,'ambiguous':False,'denied':False,'reason':'明确记住',
            'candidates':[{'kind':'experience','confidence':1,'text':'核验口径','situation':'','action':'','outcome':'','conditions':'',
            'source_event_ids':[str(source)],'evidence_status':'unverified'}]}
    memory_worker.run_one(factory,storage,model,job_id=ident)
    with factory() as s:
        assert s.get(MemoryGenerationJob,ident).status=='failed'
        assert s.scalar(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws)) is None


def test_long_log_checkpoint_recovery_never_replays_completed_chunk(factory,planned,tmp_path,monkeypatch):
    from finance_multiagent.application.workspaces import memory_generation as memory,memory_worker
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from finance_multiagent.shared.clock import now
    ws,actor=scope(factory,planned)
    source=uuid4()
    monkeypatch.setenv('FMA_MEMORY_GENERATION','1')
    with factory() as s:
        s.get(Plan,planned).execution_status='FAILED'
        for _ in range(6):logs.append(s,workspace=ws,stream=planned,event_id=uuid4(),kind='tool.result',payload={'text':'核验期间'*1000},actor=actor,plan_id=planned)
        logs.append(s,workspace=ws,stream=planned,event_id=source,kind='plan.failed',payload={},actor=actor,plan_id=planned)
        memory.schedule(s,planned);s.commit()
        ident=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id==source))
    storage=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,storage):pass
    successful=[]
    def model(job,schema,prompt,values):
        successful.append(values['events'])
        return {'candidates':[],'reason':'只有原始资料，没有可复用经验'}
    assert memory_worker.run_one(factory,storage,model,job_id=ident)
    with factory() as s:
        row=s.get(MemoryGenerationJob,ident)
        assert row.progress['cursor']==1 and row.status=='pending'
    def failure(*args):raise TimeoutError()
    memory_worker.run_one(factory,storage,failure,job_id=ident)
    with factory() as s:
        row=s.get(MemoryGenerationJob,ident)
        assert row.progress['cursor']==1
        row.available_at=now();s.commit()
    while memory_worker.run_one(factory,storage,model,job_id=ident):pass
    with factory() as s:
        row=s.get(MemoryGenerationJob,ident)
        assert row.status=='skipped' and row.calls==len(successful)+1
    assert successful[0]!=successful[1]


def test_candidate_publishes_to_real_vector_store_and_deletion_prevents_recall(factory,planned,monkeypatch):
    from finance_multiagent.application.workspaces import memory_generation as service
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob,MemoryHead
    ws,actor=scope(factory,planned)
    event=uuid4()
    monkeypatch.setenv('FMA_S5_SEMANTIC_MEMORY','1')
    monkeypatch.setenv('FMA_S5_EMBED_WORKSPACES',str(ws))
    class OfflineEmbedding:
        collection='fma_memory_session_test'
        def embed(self,value):return [1.0,0.0,0.0,0.0]
    monkeypatch.setattr(memory.embedding,'provider',lambda:OfflineEmbedding())
    value={'text':'先核对报告期再比较利润','situation':'比较公司','action':'核对期间','outcome':'发现差异',
           'conditions':'同期间同口径','source_event_ids':[str(event)],'evidence_status':'unverified'}
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=event,kind='user.message',payload={'content':'记住核验方法'},actor=actor)
        row=service.propose(s,workspace=ws,actor=actor,source=event,stream=planned,value=value,status='accepted',confidence=1,origin='intent')
        ident=row.target_id
        assert row.id != ident
        service.publish_ready(s);s.commit()
        job=s.get(MemoryJob,row.publication_id)
        assert job.status=='pending' and job.logical_id==ident
    assert memory.process_one()
    with factory() as s:
        head=s.get(MemoryHead,ident)
        assert head and head.revision==1
        service.publish_ready(s);s.commit()
    recalled=memory.semantic_lookup(ws,actor,'核对报告期')
    assert any(r['id']==str(ident) and r['evidence_status']=='unverified' for r in recalled)
    with factory() as s:
        memory.delete_memory(s,actor,ident,expected=1);s.commit()
    assert not memory.semantic_lookup(ws,actor,'核对报告期')
    with factory() as s:
        repeated=service.propose(s,workspace=ws,actor=actor,source=event,stream=planned,value=value,status='accepted',confidence=1,origin='distillation')
        assert repeated.target_id==ident and repeated.status=='deleted'


def test_receipt_replay_is_logged_without_executing_business_tool_twice(factory,planned,monkeypatch):
    import asyncio
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research.invocations import ExistingInvocationService
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.tools.gateway import ToolGateway
    from finance_multiagent.harness.tools.registry import ToolSpec
    from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
    from finance_multiagent.harness.core.contracts import RunContext,RuntimeContext,ToolCall
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    monkeypatch.setenv('FMA_SESSION_LOG_ENABLED','1')
    ws,actor=scope(factory,planned)
    with factory() as s:
        owner=root.claim(s,planned);s.commit()
    context=RuntimeContext(RunContext(str(ws),str(actor),str(owner['run_id']),'replay','main',allowed_tools={'fixture'}))
    effects=[]
    spec=ToolSpec('fixture','fixture',{'type':'object'},lambda args,ctx: effects.append(1) or {'value':'same'})
    def transcript(value):
        with factory() as s:
            root.emit(s,planned,value['type'],{k:v for k,v in value.items() if k!='type'});s.commit()
    gateway=ToolGateway(permission=PermissionManager(),emit=lambda _:None,invocations=ExistingInvocationService(),transcript=transcript)
    call=ToolCall(id='provider',name='fixture',logical_id='same-business-call')
    marker=ROOT_OWNER.set(owner)
    try:
        asyncio.run(gateway.invoke(spec,call,context))
        asyncio.run(gateway.invoke(spec,call,context))
    finally:ROOT_OWNER.reset(marker)
    assert effects==[1]
    with factory() as s:
        results=[e for e in logs.entries(s,planned) if e['type']=='transcript.tool_result']
        assert len(results)==2 and results[1]['payload']['reused'] is True
        assert results[1]['payload']['receipt_id']

@pytest.mark.parametrize("kind", ["intent", "distillation"])
def test_two_kinds_confidence_and_workspace_recall(factory, planned, tmp_path, monkeypatch, kind):
    from finance_multiagent.application.workspaces import memory_generation as service, memory_worker
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate, MemoryGenerationJob
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from sqlalchemy import text
    ws, actor = scope(factory, planned)
    monkeypatch.setenv("FMA_MEMORY_GENERATION", "1")
    event, other = uuid4(), uuid4()
    with factory() as s:
        s.execute(text("insert into workspaces(id,name,owner_id) values (:w,:n,:a)"),
                  {"w":other,"a":actor,"n":str(other)})
        s.get(Plan,planned).execution_status="SUCCEEDED"
        logs.append(s,workspace=ws,stream=planned,event_id=event,actor=actor,plan_id=planned,
                    kind="plan.created",payload={"user_input":{"question":"以后简短回答，记住核验期间的方法"}})
        if kind=="distillation":
            logs.append(s,workspace=ws,stream=planned,event_id=uuid4(),actor=actor,plan_id=planned,
                        kind="plan.succeeded",payload={})
        service.schedule(s,planned)
        for job in s.scalars(select(MemoryGenerationJob).where(MemoryGenerationJob.stream_id==planned)):
            if job.kind==kind:
                ident=job.id
            else:
                job.status="skipped"
        s.commit()
    storage=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,storage):
        pass
    def model(*args):
        common=dict(source_event_ids=[str(event)],conditions="",evidence_status="user_provided")
        result=dict(reason="长期要求",candidates=[
            dict(**common,kind="preference",key="response.length",text="简短",confidence=.95),
            dict(**common,kind="experience",text="核对期间",situation="比对",action="核对",outcome="未知",confidence=.65)])
        if kind=="intent":
            result.update(detected=True,explicit=True,ambiguous=False,denied=False,confidence=.98)
        return result
    memory_worker.run_one(factory,storage,model,job_id=ident)
    with factory() as s:
        assert s.get(MemoryGenerationJob,ident).status=="completed"
        service.publish_ready(s)
        s.commit()
        rows={r.kind:r for r in s.scalars(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws))}
        assert rows["experience"].status=="pending" and rows["experience"].confidence==.65
        assert rows["preference"].status=="published"
    assert memory.refresh_recalled(ws,actor,[])[0]["key"]=="response.detail_level"
    assert memory.refresh_recalled(other,actor,[])==[]

def test_stale_preference_confirmation_reopens_and_never_overwrites(factory,planned):
    from finance_multiagent.application.workspaces import memory_generation as service
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    ws,actor=scope(factory,planned)
    event=uuid4()
    key="response.language"
    with factory() as s:
        logs.append(s,workspace=ws,stream=planned,event_id=event,kind="user.message",payload={},actor=actor)
        memory.write_preference(s,ws,actor,key,{"text":"中文"},uuid4(),expected=0)
        value=dict(kind="preference",key=key,text="英语",conditions="",source_event_ids=[str(event)],
                   evidence_status="user_provided")
        row=service.propose(s,workspace=ws,actor=actor,source=event,stream=planned,
                            value=value,status="accepted",confidence=.99,origin="distillation")
        assert row.status=="pending" and row.expected_revision==1
        ident=row.id
        s.commit()
    with factory() as s:
        memory.write_preference(s,ws,actor,key,{"text":"法语"},uuid4(),expected=1)
        s.commit()
    with factory() as s:
        row=service.decide(s,ident,actor,version=1,decision="accept")
        assert row.status=="pending" and row.version==2
        assert service.visible(s,row,actor)["previous"]["text"]=="法语"
        s.commit()
    with factory() as s:
        service.decide(s,ident,actor,version=2,decision="accept")
        s.flush()
        service.publish_ready(s)
        s.commit()
        pref=memory.preferences(s,ws,actor,key)[0]
        assert pref.revision==3 and pref.content["text"]=="英语"


def test_vector_conflict_goes_to_review_and_updates_current_revision(factory,planned,monkeypatch,tmp_path):
    from finance_multiagent.application.workspaces import memory_generation as service, memory_worker
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob,MemoryCandidate
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from types import SimpleNamespace
    ws,actor=scope(factory,planned)
    event=uuid4()
    monkeypatch.setenv("FMA_MEMORY_GENERATION","1")
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY","1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES",str(ws))
    provider=SimpleNamespace(collection="fma_memory_conflict_4",embed=lambda value:[1.,0.,0.,0.])
    monkeypatch.setattr(memory.embedding,"provider",lambda:provider)
    with factory() as s:
        old=memory.enqueue(s,workspace=ws,actor=actor,source_event=uuid4(),kind="experience",
            content={"text":"按年度比较","conditions":"同口径","action":"比较","outcome":"成功"},source={})
        logs.append(s,workspace=ws,stream=planned,event_id=event,kind="plan.created",payload={},actor=actor)
        service.schedule(s,planned)
        s.commit()
        ident=s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id==event))
    assert memory.process_one()
    store=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,store):
        pass
    def model(job,schema,prompt,data):
        if "history" in data:
            assert data["history"][0]["outcome"]=="成功"
            return dict(relation="conflict",index=0,reason="执行效果不同")
        return dict(detected=True,explicit=True,denied=False,ambiguous=False,confidence=.99,
                    candidates=[dict(kind="experience",text="按年度比较",conditions="同口径",
                    situation="财报",action="比较",outcome="失败",source_event_ids=[str(event)],
                    evidence_status="observed",confidence=.95)],reason="记住经验")
    memory_worker.run_one(factory,store,model,job_id=ident)
    with factory() as s:
        row=s.scalar(select(MemoryCandidate).where(MemoryCandidate.source_id==event))
        assert row.status=="pending" and row.target_id==old.logical_id and row.operation=="conflict"
        assert s.get(MemoryGenerationJob,ident).calls==2
        service.decide(s,row.id,actor,version=1,decision="accept")
        s.flush()
        service.publish_ready(s)
        s.commit()
    assert memory.process_one()
    item,=memory.semantic_lookup(ws,actor,"年度")
    assert item["outcome"]=="失败" and item["revision"]==2
    assert "source_event_ids" not in item


def test_legacy_reindex_preserves_id_expiry_metadata_and_switches_only_after_publish(factory,planned,monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace
    from finance_multiagent.application.workspaces.memory_migration import migrate_one
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.shared.clock import now
    ws,actor=scope(factory,planned)
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY","1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES",str(ws))
    provider=SimpleNamespace(collection="fma_memory_reindex_4",embed=lambda value:[1.,0.,0.,0.])
    monkeypatch.setattr(memory.embedding,"provider",lambda:provider)
    logical,point,event=uuid4(),uuid4(),uuid4()
    expiry=(now()+timedelta(days=1)).isoformat()
    old={"workspace_id":str(ws),"logical_id":str(logical),"revision":7,"source_event_id":str(event),
         "kind":"failure","text":"历史记录","source":{"events":[str(event)]},"valid_until":expiry}
    memory.Vectors(provider.collection).publish(point,provider.embed("历史记录"),old)
    with factory() as s:
        s.add(MemoryHead(logical_id=logical,workspace_id=ws,revision=7,collection=provider.collection,
                         point_id=point,updated_at=now()))
        s.commit()
        assert migrate_one(s,ws,actor,logical)=="ready"
        for _ in range(2):
            assert migrate_one(s,ws,actor,logical,apply=True)=="pending"
            s.commit()
        assert s.get(MemoryHead,logical).revision==7
    assert memory.process_one()
    with factory() as s:
        assert migrate_one(s,ws,actor,logical,apply=True)=="skipped"
        head=s.get(MemoryHead,logical)
        data=memory.vector_detail(s,head)
        assert head.revision==8 and data["source"]["events"]==[str(event)]
        assert data["kind"]=="experience" and data["valid_until"]==expiry and not data["outcome"]
        assert memory.Vectors(provider.collection).read(point)==old


def test_preference_alias_dedup_explicit_update_and_delete_fence(factory,planned):
    from finance_multiagent.application.workspaces import memory_generation as service
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    ws,actor=scope(factory,planned)
    with factory() as s:
        def request(value,explicit=False):
            event=uuid4()
            logs.append(s,workspace=ws,stream=planned,event_id=event,kind="user.message",payload={"content":value},actor=actor)
            return service.propose(s,workspace=ws,actor=actor,source=event,stream=planned,
                value=dict(kind="preference",key="response.length",text=value,conditions="",
                           evidence_status="user_provided",source_event_ids=[str(event)],update_requested=explicit),
                status="accepted",confidence=.95,origin="intent" if explicit else "distillation",explicit=explicit)
        first=request("简洁回答",True)
        service.publish_ready(s)
        assert first.status=="published" and request("回复不要太长").status=="suppressed"
        change=request("详细回答",True)
        service.publish_ready(s)
        assert change.status=="published" and change.target_id==first.target_id
        assert memory.preferences(s,ws,actor)[0].revision==2
        memory.delete_memory(s,actor,change.target_id,expected=2)
        assert "content" not in service.visible(s,change,actor)
        assert request("详细回答").status=="suppressed"
        again=request("详细回答",True)
        service.publish_ready(s)
        assert again.status=="published" and again.target_id!=change.target_id
        s.rollback()


def test_legacy_reextraction_requires_review_and_keeps_authoritative_version(factory,planned,monkeypatch,tmp_path):
    from types import SimpleNamespace
    from finance_multiagent.application.workspaces.memory_migration import migrate_one
    from finance_multiagent.application.workspaces import memory_worker,memory_generation
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob,MemoryCandidate
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.shared.clock import now
    ws,actor=scope(factory,planned)
    for name in ["FMA_MEMORY_GENERATION","FMA_SESSION_LOG_ENABLED","FMA_S5_SEMANTIC_MEMORY"]:
        monkeypatch.setenv(name,"1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES",str(ws))
    provider=SimpleNamespace(collection="fma_memory_reextract_4",embed=lambda value:[1.,0.,0.,0.])
    monkeypatch.setattr(memory.embedding,"provider",lambda:provider)
    logical,point,event=uuid4(),uuid4(),uuid4()
    old={"workspace_id":str(ws),"logical_id":str(logical),"revision":1,"source_event_id":str(event),
         "kind":"method","text":"比较报表先统一期间","source":{"events":[str(event)]}}
    memory.Vectors(provider.collection).publish(point,provider.embed("原文"),old)
    with factory() as s:
        s.add(MemoryHead(logical_id=logical,workspace_id=ws,revision=1,collection=provider.collection,
                         point_id=point,updated_at=now()))
        s.commit()
        assert migrate_one(s,ws,actor,logical,apply=True,reextract=True)=="pending_review_job"
        assert migrate_one(s,ws,actor,logical,apply=True)=="review_pending"
        s.commit()
        job=s.scalar(select(MemoryGenerationJob).where(MemoryGenerationJob.workspace_id==ws))
    store=FileSessionLogs(tmp_path)
    while logs.archive_one(factory,store):
        pass
    def model(current,schema,prompt,data):
        assert data["legacy_content"]["text"]==old["text"]
        return dict(reason="保留历史", candidates=[dict(kind="experience",text=old["text"],situation="比较报表",
            action="统一期间",conditions="",outcome="未记录",evidence_status="observed",confidence=.99,
            source_event_ids=[str(current.source_id)])])
    memory_worker.run_one(factory,store,model,job_id=job.id)
    with factory() as s:
        job=s.get(MemoryGenerationJob,job.id)
        assert job.status=="completed" and job.calls==1 and job.input_bytes>0,job.error
        candidate=s.scalar(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws))
        assert candidate.status=="pending" and candidate.content["evidence_status"]=="unverified"
        assert s.get(MemoryHead,logical).revision==1
        memory_generation.decide(s,candidate.id,actor,version=1,decision="accept")
        s.flush()
        memory_generation.publish_ready(s)
        s.commit()
    assert memory.process_one()
    with factory() as s:
        head=s.get(MemoryHead,logical)
        data=memory.vector_detail(s,head)
        assert head.revision==2 and data["source"]["previous_events"]==[str(event)]
