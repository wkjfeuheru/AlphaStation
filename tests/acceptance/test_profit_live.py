"""Live model + real MCP + isolated JS/Bash; missing financial context stays missing."""
import json
import os
from pathlib import Path
from threading import Event,Thread

import pytest
from sqlalchemy import select
from support.profit_chain import finance_source,claim,PROGRAM,TOOLS

pytestmark=pytest.mark.skipif(os.getenv('FMA_PROFIT_LIVE')!='1',reason='explicit live profit acceptance required')


def test_live_model_parallel_finance_queries_and_verified_calculation(factory,planned,finance_source):
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.application.research.agent_tools import planner_tools
    from finance_multiagent.application.workspaces.tools import for_owner
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    owner,profile,workspace=claim(factory,planned)
    native=NativeChatModel(model=os.environ['MODEL_STANDARD'],api_key=os.environ['MODEL_KEY'],
                           base_url=os.environ['MODEL_URL'],timeout=40)
    class Bounded:
        calls=0
        def request_size(self,request):return native.request_size(request)
        async def complete(self,request,context):
            self.calls+=1
            assert self.calls<=4,'live model request cap exceeded'
            return await native.complete(request.override(max_output_tokens=3000),context)
    backend=Bounded()
    done,stopped=Event(),Event()
    heartbeat=Thread(target=_heartbeat,args=(owner,done,stopped),daemon=True)
    token=ROOT_OWNER.set(owner);heartbeat.start()
    try:
        result=run_agent(mode='task',tools=[*for_owner(owner),*planner_tools(owner,'profit-live')],
            checkpoint_thread=f'profit-live:{planned}',
            user_text='Call execute_code exactly once with tools='+json.dumps(TOOLS)+' and the following exact JavaScript body. Then reply DONE. Do not invent or repair missing metadata.\n'+PROGRAM,
            prompt='Execute the explicit acceptance task using the supplied program. Do not call other tools or repeat execute_code.',
            on_token=lambda *_:None,should_stop=stopped.is_set,model=backend,
            saver=SqlCheckpointStore(factory.kw['bind']),budget=ModelBudget(workspace,'leader',plan_id=planned),profile=profile)
    finally:
        done.set();heartbeat.join();ROOT_OWNER.reset(token)
    assert not stopped.is_set()
    assert 'DONE' in result[0]
    assert len(finance_source)==2
    with factory() as session:
        reads=list(session.scalars(select(WorkspaceToolCall).where(WorkspaceToolCall.workspace_id==workspace,
                                                                 WorkspaceToolCall.tool=='read')))
        assert len(reads)==1 and reads[0].status=='succeeded'
        report=json.loads(reads[0].result['text'])
        assert report['status'] in {'ok','partial','unavailable'}
        assert len(report['comparisons'])+len(report['excluded'])==2
        if report['status']=='unavailable':
            assert not report['metrics'] and not report['ranking']
            assert all(row['code'] in {'missing_context','missing_measure','unknown_unit','incomparable',
                                      'nonpositive_base','ambiguous_value'} for row in report['excluded'])
        ledger=list(session.scalars(select(CostLedger).where(CostLedger.plan_id==planned)))
        assert ledger and sum(row.prompt_tokens+row.completion_tokens for row in ledger)>0
    Path('/results/live-evidence.json').write_text(json.dumps({'synthetic':False,'model':os.environ['MODEL_STANDARD'],
        'model_requests':backend.calls,'source_requests':len(finance_source),'report':report},ensure_ascii=False,indent=2),encoding='utf-8')
