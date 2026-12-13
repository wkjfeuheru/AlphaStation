import os
from uuid import UUID
import pytest
from sqlalchemy import select
from finance_multiagent.shared.errors import DomainError

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST")!="1", reason="isolated stores required")


def test_budget_extension_is_owner_version_and_cap_bound(factory, planned):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.application.delivery.requests import Decision
    from finance_multiagent.application.api.delivery import respond
    from finance_multiagent.application.delivery.requests import action_view
    from finance_multiagent.application.api.delivery import actions
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.shared.ids import encode_id
    from types import SimpleNamespace
    req=SimpleNamespace(state=SimpleNamespace(request_id="budget-test"), url=SimpleNamespace(path="/api/v1/actions/test/respond"))
    with factory() as s:
        plan=root.locked(s,planned)
        user=s.get(User,UUID(plan.root_spec["initiator_id"]))
        ws=s.get(Workspace,plan.workspace_id)
        ws.budget_caps={"tool_calls":"110"}
        owner=root.claim(s,planned)
        budget.hold(s,planned,"tool_calls","spent",100)
        budget.settle(s,planned,"tool_calls","spent",100)
        with pytest.raises(DomainError) as exhausted:
            budget.hold(s,planned,"tool_calls","next",2)
        root.fail(s,owner,exhausted.value)
        row=s.scalar(select(PendingAction).where(PendingAction.kind=="extend_budget", PendingAction.plan_id==planned))
        assert row is not None and float(row.detail["requested_increase"]["tool_calls"])==2
        view=action_view(s,row)
        pa=encode_id("pa",row.id)
        s.commit()
        token=actor_id.set(user.id)
        try:
            page=actions(workspace_id=encode_id("ws",ws.id),kind="extend_budget",s=s)
            assert [item["id"] for item in page["items"]]==[pa]
            assert not actions(plan_id=encode_id("pl",plan.id),kind="confirm_delivery",s=s)["items"]
            body=Decision(action="extend_budget",expected_version=row.version,
                expected_budget_version=view["budget_version"],requested_increase={"tool_calls":"10"},content="补充剩余取数")
            for changed, code in [({"expected_budget_version":"old"},"stale_version"),
                                  ({"requested_increase":{"tool_calls":"11"}},"quota_exceeded")]:
                with pytest.raises(DomainError) as err:
                    respond(pa,body.model_copy(update=changed),req,s)
                assert err.value.code==code
                s.rollback()
            assert respond(pa,body,req,s)["status"]=="resolved"
            assert respond(pa,body,req,s)["status"]=="resolved"
            a=budget.account(s,planned,"tool_calls")
            assert (a.limit_amount,a.spent,a.held)==(110,100,0)
            assert root.locked(s,planned).execution_status=="PENDING"
        finally:
            actor_id.reset(token)


def test_gateway_breaker_shared_with_scope_isolation():
    from finance_multiagent.infrastructure.cache import admission as pressure
    from uuid import uuid4
    scope=pressure.key(uuid4(),"provider","auth")
    for _ in range(5):
        ticket=pressure.admit(scope)
        pressure.settle(scope,ticket,failed=True)
    with pytest.raises(DomainError) as held:
        pressure.admit(scope)
    assert held.value.code=="circuit_open"
    other=pressure.key(uuid4(),"provider","auth")
    pressure.admit(other)
    # Advance the cooldown for this disposable scope and exercise single-probe recovery.
    from finance_multiagent.infrastructure.cache.redis import redis_client
    with redis_client() as client:
        client.delete(scope+":open")
    probe = pressure.admit(scope)
    with pytest.raises(DomainError,match="熔断"):
        pressure.admit(scope)
    pressure.settle(scope,probe,failed=None)
    probe = pressure.admit(scope)
    pressure.settle(scope,probe,failed=False)
    pressure.admit(scope)


def test_maintenance_keeps_active_context_and_expires_terminal(factory, planned):
    from datetime import timedelta
    from sqlalchemy import text
    from uuid import uuid4
    from finance_multiagent.application.operations import retention
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.shared.clock import now
    from finance_multiagent.infrastructure.persistence.models.knowledge import ContextSnapshot
    with factory() as s:
        plan = root_execution.locked(s,planned)
        stamp = now()
        thread=f"plan:{plan.id}:v1"
        s.execute(text("INSERT INTO agent_checkpoints(namespace,revision,state) "
                       "VALUES (:thread,1,'{}')"),{"thread":thread})
        snap = ContextSnapshot(id=uuid4(),workspace_id=plan.workspace_id,plan_id=plan.id,run_kind="plan",
                    run_id=uuid4(),state_hash="fixture",payload={},status="ready",created_at=stamp-timedelta(days=40))
        s.add(snap)
        s.flush()
        from finance_multiagent.infrastructure.persistence.models.models import AuditLog
        old,recent=uuid4(),uuid4()
        for ident,age in [(old,181),(recent,179)]:
            s.add(AuditLog(id=ident,workspace_id=plan.workspace_id,actor_id="fixture",action="view",
                    created_at=stamp-timedelta(days=age)))
        s.flush()
        retention.database(s,stamp)
        assert s.get(ContextSnapshot,snap.id) is not None
        assert s.get(AuditLog,old) is not None
        assert s.scalar(text("SELECT count(*) FROM agent_checkpoints WHERE namespace=:thread"),{"thread":thread})==1
        root_execution.transition(s,plan,"FAILED")
        plan.ended_at = stamp-timedelta(days=31)
        s.flush()
        savepoint=s.begin_nested()
        retention.database(s,stamp)
        assert not s.scalar(select(AuditLog.id).where(AuditLog.id==old))
        savepoint.rollback()
        assert s.scalar(select(AuditLog.id).where(AuditLog.id==old))==old
        retention.database(s,stamp)
        assert s.scalar(text("select count(*) from research_context_snapshots where id=:id"),{"id":snap.id}) == 0
        assert s.scalar(select(AuditLog.id).where(AuditLog.id==old)) is None
        assert s.scalar(select(AuditLog.id).where(AuditLog.id==recent))==recent
        assert s.scalar(text("SELECT count(*) FROM agent_checkpoints WHERE namespace=:thread"),{"thread":thread})==0
        s.rollback()


def test_source_conflict_parks_only_dependent_branch(factory, planned, monkeypatch):
    from uuid import uuid4
    from datetime import timedelta
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.application.sources.observations import normalize_result
    from finance_multiagent.application.provenance.evidence import publish
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.ids import encode_id
    monkeypatch.delenv("FMA_SOURCE_PRIORITY",raising=False)
    with factory() as s:
        plan=root.locked(s,planned)
        owner=root.claim(s,planned)
        refs=[]
        for name,value in [("issuer","2.5"),("vendor","3.00")]:
            policy=SourcePolicy(id=uuid4(),workspace_id=plan.workspace_id,source=name,tool="test",version=1,
                basis="fixture", use={"read":True,"origin":name,"retention":"response","retention_days":1},
                created_at=now(), valid_until=now()+timedelta(days=1))
            receipt=ProvenanceRecord(id=uuid4(),workspace_id=plan.workspace_id,plan_id=planned,
                                     agent="leader",source=name,created_at=now())
            s.add_all([policy,receipt]);s.flush()
            raw={"subject":"A","metric":"营业收入","unit":"万元","value":value,"period":"2025-12-31",
                 "currency":"CNY","consolidation":"合并","revision":"first"}
            adapted=normalize_result("financekb-fundamentals","get_financial_statements",{"items":[raw]})
            refs.extend(publish(s,encode_id("prv",receipt.id),plan.workspace_id,planned,policy,adapted))
        graph.write_todos(s,owner,{"request_id":"multi","base_version":1,"reason":"比较来源","add":[
            {"key":key,"kind":"tool","tool":"market.quote","objective":key,"arguments":args}
            for key,args in [("dependent",{"refs":refs}),("independent",{})]]})
        owners=branch.claim(s,planned,capacity=2,validate=lambda *_:"fixture")
        assert [o["task_key"] for o in owners]==["independent"]
        task=graph.rows(s,plan)["dependent"]
        assert task.waiting_reason=="source_conflict" and task.brief["source_conflicts"][0]["selected"] is None
        from finance_multiagent.application.provenance.source_conflicts import resolve_inputs
        monkeypatch.setenv("FMA_SOURCE_PRIORITY","issuer")
        assert resolve_inputs(s,plan,task,{"refs":refs})["refs"]==[refs[0]]
        s.rollback()


def test_workspace_preferences_use_versioned_keys(factory,planned):
    from uuid import uuid4
    from finance_multiagent.application.research import memory, root_state
    with factory() as s:
        plan=root_state.locked(s,planned)
        actor=UUID(plan.root_spec["initiator_id"])
        def save(key, text, expected):
            return memory.write_preference(s,plan.workspace_id,actor,key,{"text":text},uuid4(),expected=expected)
        first=save("回答长度","简短",0)
        second=save("response.detail_level","详细",1)
        assert first.logical_id==second.logical_id and second.revision==2 and not first.current
        assert memory.preferences(s,plan.workspace_id,actor)==[second]
        s.rollback()


def test_retention_keeps_historical_audit_for_retained_result(factory,planned):
    from datetime import timedelta
    from uuid import uuid4
    from finance_multiagent.application.operations import retention
    from finance_multiagent.application.delivery.results import service as result_delivery
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.infrastructure.persistence.models.models import AuditLog
    from finance_multiagent.shared.clock import now
    with factory() as s:
        owner=root.claim(s,planned)
        plan,run=root.guard(s,owner)
        result,_,_=result_delivery.add_version(s,plan,run,ResultBody(summary="留存的研究成果"))
        root.finish(s,owner,{"summary":"完成"})
        stamp=now()
        plan.ended_at=stamp-timedelta(days=182)
        row=AuditLog(id=uuid4(),workspace_id=plan.workspace_id,actor_id="fixture",action="view",
                     target_type="result_version",target_id=result.id,created_at=plan.ended_at)
        s.add(row);s.flush()
        retention.database(s,stamp)
        assert s.scalar(select(AuditLog.id).where(AuditLog.id==row.id))==row.id
        s.rollback()
