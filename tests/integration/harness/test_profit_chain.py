import json
import os
from threading import Event, Thread

import pytest
from sqlalchemy import select
from support.profit_chain import finance_source, claim, PROGRAM, TOOLS

pytestmark=pytest.mark.skipif(os.getenv('FMA_S4_TEST')!='1',reason='requires isolated Docker and PostgreSQL')


def test_parallel_queries_frozen_inputs_bash_calculation_and_receipt_replay(factory, planned, finance_source, monkeypatch):
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.harness.core.contracts import RuntimeContext,RunContext
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    from finance_multiagent.composition.agents import program_runtime
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.harness.tools.registry import model_name
    from finance_multiagent.application.research import programs
    original_answer=programs.answer
    def diagnostic_answer(*args):
        reply=original_answer(*args)
        if reply['status']!='ok':print('gateway diagnostic',reply)
        return reply
    monkeypatch.setattr(programs,'answer',diagnostic_answer)
    owner,profile,workspace=claim(factory,planned)
    context=RuntimeContext(RunContext(str(workspace),'test',str(owner['run_id']),'profit','main',
                                    allowed_tools=frozenset(map(model_name,TOOLS))))
    done,stopped=Event(),Event()
    heartbeat=Thread(target=_heartbeat,args=(owner,done,stopped),daemon=True)
    root_token=ROOT_OWNER.set(owner);call_token=tool_call_id.set('profit-comparison')
    heartbeat.start()
    try:
        middleware=PTCMiddleware(program_runtime(owner))
        args={'code':PROGRAM}  # Auto-admission must resolve model aliases back to qualified tools.
        try:
            result=middleware.execute(args,context)
        except Exception:
            from finance_multiagent.application.research.programs import broker
            from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
            with factory() as session:
                for stage in session.scalars(select(SandboxExecution).where(SandboxExecution.plan_id==planned)):
                    print('sandbox diagnostic',stage.error,broker().inspect(stage.id))
                for call in session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id==planned)):
                    print('call diagnostic',call.tool,call.status,call.error,call.result)
            raise
        report=json.loads(result['summary'])
        assert report['status']=='ok' and len(report['comparisons'])==2
        assert [r['growth_rate'] for r in report['ranking']]==['0.5','0.2']
        assert len(finance_source)==2
        assert middleware.execute(args,context)==result
        assert len(finance_source)==2
        with factory() as session:
            calls=list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id==planned)))
            assert len(calls)==6 and all(c.status=='succeeded' for c in calls)
            sources=list(session.scalars(select(ProvenanceRecord).where(ProvenanceRecord.plan_id==planned,
                                                                        ProvenanceRecord.source=='iwencai')))
            assert len(sources)==2
            assert all(row.plan_run_id==owner['run_id'] and row.task_run_id is None for row in sources)
    finally:
        done.set();heartbeat.join();tool_call_id.reset(call_token);ROOT_OWNER.reset(root_token)
    assert not stopped.is_set()


def test_child_uses_same_chain_without_expanding_grant_or_parent_ownership(factory,planned,finance_source,monkeypatch):
    from finance_multiagent.application.research import branches,delegation,root_state,subagent_worker
    from finance_multiagent.application.compat.profiles import from_legacy
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.harness.core.contracts import RuntimeContext,RunContext
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    from finance_multiagent.composition.agents import program_runtime
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord,Task
    from finance_multiagent.shared.errors import DomainError
    with factory() as session:
        plan=root_state.locked(session,planned)
        plan.root_spec={**plan.root_spec,'harness_profile':from_legacy('hybrid').to_dict()}
        root_owner=root_state.claim(session,planned)
        delegation.dispatch(session,root_owner,{'role_id':'financial_analyst','base_version':1,
            'goal':'核验两家公司净利润同比','task_grant':{'tools':[*TOOLS,'execute_code'],'skills':[]}},request_id='child-profit')
        child,=branches.claim(session,planned,capacity=1)
        workspace=plan.workspace_id
        session.commit()
    def model(**kwargs):
        owner=TASK_OWNER.get()
        context=RuntimeContext(RunContext(str(workspace),'test',str(owner['run_id']),'child-profit','subagent',
                                         depth=1,allowed_tools=frozenset(TOOLS)))
        middleware=PTCMiddleware(program_runtime(owner))
        token=tool_call_id.set('unauthorized-child-call')
        try:
            with pytest.raises(DomainError) as denied:
                middleware.execute({'tools':['iwencai::query_market_data'],'code':"return {summary:'forbidden'}"},context)
            assert denied.value.code=='permission_denied' and not finance_source
        finally:tool_call_id.reset(token)
        token=tool_call_id.set('child-profit-call')
        try:
            args={'tools':TOOLS,'code':PROGRAM}
            result=middleware.execute(args,context)
            assert middleware.execute(args,context)==result
            assert len(finance_source)==2
        finally:tool_call_id.reset(token)
        assert json.loads(result['summary'])['status']=='ok'
        return json.dumps({'summary':'verified two-company comparison'}),{},None
    monkeypatch.setattr(subagent_worker,'run_agent',model)
    branches.dispatch(child)
    with factory() as session:
        task=session.get(Task,child['task_id'])
        from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
        calls=list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id==planned)))
        assert task.status=='SUCCEEDED',(task.last_error,task.waiting_reason,
                                         [(call.tool,call.status,call.error) for call in calls])
        assert len(calls)==6 and all(call.status=='succeeded' for call in calls)
        from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
        account=session.get(BudgetAccount,(planned,'tool_calls'))
        assert account.spent==6 and account.held==0
        records=list(session.scalars(select(ProvenanceRecord).where(ProvenanceRecord.plan_id==planned,
                                                                    ProvenanceRecord.source=='iwencai')))
        assert len(records)==2 and len(finance_source)==2
        assert all(row.task_run_id==child['run_id'] and row.plan_run_id is None for row in records)


def test_disablement_reaches_main_child_workflow_and_ptc(factory, planned, finance_source):
    from types import SimpleNamespace
    from finance_multiagent.application.research import agent_tools, execution, programs, roles
    from finance_multiagent.harness.tools.catalog import ToolCatalog
    from finance_multiagent.infrastructure.persistence.models.models import Connector, Plan
    from finance_multiagent.shared.errors import DomainError

    owner, _, _ = claim(factory, planned)
    name = "iwencai::query_finance_data"
    source = lambda: agent_tools.planner_tools(owner, "research")
    catalog = ToolCatalog(source)
    assert catalog.load(name)["caller_modes"] == ["direct", "ptc"]
    with factory() as s:
        plan = s.get(Plan, planned)
        workflow = SimpleNamespace(profile="financial_analyst", workspace_id=plan.workspace_id,
                                   brief={}, skill_binding=None, tool_grant=None)
        role = roles.active("financial_analyst")
        registration = SimpleNamespace(role_id=role.id, role_fingerprint=role.fingerprint,
                                       grant={"tools":[name], "skills":[]})
        child = SimpleNamespace(effective_grant=agent_tools.effective(s, plan, registration))
        program = SimpleNamespace(tools=[name])
        assert name in agent_tools.live_tools(s, plan, child)
        assert name in {v.qualified_name for v, _ in execution.surface(s, workflow)}
        assert name in programs.grants(s, plan, program, {"javascript": "image"})
        connector = s.scalar(select(Connector).where(Connector.name == "iwencai"))
        connector.enabled_tools = []
        s.commit()
        assert name not in agent_tools.live_tools(s, plan, child)
        assert not execution.surface(s, workflow)
        with pytest.raises(DomainError) as error:
            programs.grants(s, plan, program, {"javascript": "image"})
        assert error.value.code == "permission_denied"
    with pytest.raises(DomainError) as error:
        catalog.load(name)
    assert error.value.code == "permission_denied"
    assert not finance_source
