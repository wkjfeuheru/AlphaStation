"""Fourth-batch regression checks using real research, actor and invocation records."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4
import asyncio
import httpx
import os

import pytest
from sqlalchemy import event, select

from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Thread
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.clock import now
from finance_multiagent.application.research import root_state as root

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="requires isolated database")


def test_waiting_research_applies_initial_budget_only(factory, planned, monkeypatch):
    from finance_multiagent.application.research import controls as controls
    with factory() as s:
        p = root.locked(s, planned)
        user = s.get(User, UUID(p.root_spec["initiator_id"]))
        tokens = s.get(BudgetAccount,(p.id,"tokens"))
        tokens.limit_amount = p.active_since = None
        s.commit()
        assert root.claim(s,p.id) is None
        s.commit()
        monkeypatch.setenv("FMA_RESEARCH_BUDGET_CONFIG", '{"tokens":{"limit":1234},"cost_cny":{"limit":9999}}')
        old_cost = s.get(BudgetAccount,(p.id,"cost_cny")).limit_amount
        with pytest.raises(DomainError, match="版本"):
            controls.complete_initial_budget(s,p,user,"0")
        s.rollback()
        tokens.held = 1
        s.flush()
        with pytest.raises(DomainError, match="消费记录"):
            controls.complete_initial_budget(s,p,user,str(p.plan_version))
        s.rollback()
        controls.complete_initial_budget(s,p,user,str(p.plan_version))
        s.commit()
        assert p.execution_status == "PENDING" and p.current_plan_run_id is None
        assert tokens.limit_amount == 1234 and s.get(BudgetAccount,(p.id,"cost_cny")).limit_amount == old_cost
        owner = root.claim(s,p.id)
        assert owner and owner["plan_id"] == planned
        with pytest.raises(DomainError):
            controls.complete_initial_budget(s,p,user,str(p.plan_version))


def test_initial_budget_http_retries_only_missing_caps(factory, planned, monkeypatch):
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.accounts.auth import hash_password
    with factory() as s:
        plan = root.locked(s,planned)
        user = s.get(User, UUID(plan.root_spec["initiator_id"]))
        user.password_hash = hash_password("isolated-test-password")
        email = user.email
        s.get(BudgetAccount,(plan.id,"tokens")).limit_amount = plan.active_since = None
        s.commit()
        assert root.claim(s,planned) is None
        s.commit()
    async def exercise():
        path = "/api/v1/plans/" + encode_id("pl",planned)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="https://test") as client:
            login = await client.post("/api/v1/auth/login",json={"email":email,"password":"isolated-test-password"})
            client.headers["x-csrf-token"] = login.json()["csrf_token"]
            detail = (await client.get(path)).json()
            assert detail["can_complete_initial_budget"]
            endpoint = path + "/initial-budget"
            assert (await client.post(endpoint,headers={"If-Match":"0"})).status_code == 409
            client.headers["If-Match"] = str(detail["plan_version"])
            for config in ("{}", '{"tokens":{"limit":"invalid"}}'):
                monkeypatch.setenv("FMA_RESEARCH_BUDGET_CONFIG",config)
                denied = await client.post(endpoint)
                assert 400 <= denied.status_code < 500 or denied.json().get("error",{}).get("code")=="budget_unconfigured", denied.text
                assert (await client.get(path)).json()["execution_status"] == "WAITING"
            monkeypatch.setenv("FMA_RESEARCH_BUDGET_CONFIG",'{"tokens":{"limit":100}}')
            accepted = await client.post(endpoint)
            assert accepted.status_code == 202 and accepted.json()["execution_status"]=="PENDING", accepted.text
    asyncio.run(exercise())


def test_program_capability_allows_direct_nodes_but_does_not_grant_unknown_tools(factory, planned):
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import programs as ptc_runtime
    with factory() as s:
        p = root.locked(s, planned)
        p.execution_mode = "ptc"
        from finance_multiagent.application.compat.profiles import from_legacy
        p.root_spec = {**p.root_spec, "harness_profile": from_legacy("ptc").to_dict()}
        node = graph.Node(key="quote",kind="tool",tool="demo::quote",objective="查询")
        graph.validate({node.key:node},p)
        for operation in (lambda:ptc_runtime.authorize_node(s,p,node),
                          lambda:branch_runtime.tool_for(s,p,node)):
            with pytest.raises(DomainError) as exc:
                operation()
            assert exc.value.code == "capability_unavailable"


def make_turn(s, ws, thread, actor, seq, status="queued", content="问题", answer=None):
    row = Turn(id=uuid4(),workspace_id=ws,thread_id=thread,seq=seq,status=status,created_at=now(),
               input_json={"content":content,"initiator_id":str(actor)},answer_json={"content":answer} if answer else None)
    s.add(row)
    s.flush()
    return row


def make_thread(s, p):
    thread = Thread(id=uuid4(), workspace_id=p.workspace_id, created_by=p.root_spec["initiator_id"],created_at=now(),updated_at=now())
    s.add(thread)
    s.flush()
    return thread


@pytest.mark.parametrize("role,allowed", [("admin",True),("member",False)])
def test_worker_uses_current_initiator_authority(factory, planned, monkeypatch, role, allowed):
    from finance_multiagent.composition import worker
    from finance_multiagent.application.accounts.access import current_user
    with factory() as s:
        p = s.get(Plan,planned)
        actor = User(id=uuid4(),email=f"{uuid4()}@test.invalid",display_name="other",role=role,password_hash="unused")
        s.add(actor)
        turn = make_turn(s,p.workspace_id,make_thread(s,p).id,actor.id,1)
        ident, expected = turn.id, actor.id
        s.commit()
    observed = []
    def create_draft(session, claimed, token):
        from finance_multiagent.application.automations import service as automations
        from finance_multiagent.infrastructure.persistence.models.models import AuditLog
        caller = current_user(session)
        observed.append(caller.id)
        row = session.get(Turn,claimed)
        draft = automations.create(session, {"workspace_id":encode_id("ws",row.workspace_id),
            "name":"执行身份核验","instructions":"研究","schedule_type":"daily","schedule_config":{"time":"08:00"},"status":"draft"},
            request_id=str(claimed))
        assert draft["owner_id"] == encode_id("us", caller.id)
        audit = session.scalar(select(AuditLog).where(AuditLog.action=="automation.create",
                                                      AuditLog.request_id==str(claimed)))
        assert audit.actor_id == encode_id("us", caller.id)
    monkeypatch.setattr(worker,"execute_turn",create_draft)
    worker._run_one({"turn_id":str(ident)})
    assert observed == ([expected] if allowed else [])
    if not allowed:
        with factory() as s:
            assert s.get(Turn,ident).status == "failed"


def test_historical_turn_requires_audited_initiator(factory, planned):
    from finance_multiagent.composition.worker import turn_actor
    from finance_multiagent.application.operations.audit import record
    with factory() as s:
        p = s.get(Plan,planned)
        actor = s.get(User, UUID(p.root_spec["initiator_id"]))
        turn = make_turn(s,p.workspace_id,make_thread(s,p).id,actor.id,1)
        turn.input_json = {"content":"历史请求"}
        s.commit()
        with pytest.raises(DomainError) as denied:
            turn_actor(s,turn)
        assert denied.value.code == "permission_denied"
        record(s,workspace_id=p.workspace_id,actor=actor,action="turn.submit",target_type="turn",
               target_id=turn.id, detail={},request_id=str(uuid4()))
        s.commit()
        assert turn_actor(s,turn) == actor.id
        actor.status = "disabled"
        s.commit()
        with pytest.raises(DomainError):
            turn_actor(s,turn)


def test_replays_successful_visible_turns_after_checkpoint(factory, planned):
    from finance_multiagent.application.conversations import runner
    with factory() as s:
        p = s.get(Plan,planned)
        thread = make_thread(s,p).id
        def turn(seq,status,question,answer=None):
            return make_turn(s,p.workspace_id,thread,p.root_spec["initiator_id"],seq,status,question,answer)
        prior = turn(1,"succeeded","前文","早先的答复")
        prior.checkpoint_id = "unavailable"
        p.origin_thread_id = thread
        public = encode_id("pl",p.id)
        shortcut = turn(2,"succeeded","查宁德时代最新股价","研究已创建\n\n研究记录："+public)
        turn(3,"failed","失败回合","不应回放")
        current = turn(4,"running","刚才那家公司呢")
        history = runner.committed_history(s,current,lambda _: None)
        assert [m["role"] for m in history] == ["user","assistant","user","assistant"]
        assert "宁德时代" in history[2]["content"] and public in history[3]["content"]
        assert "研究已创建" in history[3]["content"]
        history = runner.committed_history(s,current,lambda _: {"channel_values":{"messages":[{"role":"assistant","content":"checkpoint"}]}})
        assert [m["content"] for m in history][:2] == ["checkpoint","查宁德时代最新股价"]
        shortcut.answer_json = {**shortcut.answer_json, "citations":[{"provenance_id":"prv_"+uuid4().hex}]}
        history = runner.committed_history(s,current,lambda _: None)
        assert history[-1]["content"] == "研究记录：" + public


def test_concurrent_revision_versions_keep_common_parent(factory, planned):
    from finance_multiagent.infrastructure.persistence.models import delivery as db
    from finance_multiagent.application.delivery.results import service as delivery
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from integration.application.test_s6_runtime import close
    base_id, _ = close(factory, planned, ResultBody(summary="方法说明"))
    revisions = []
    with factory() as s:
        p = root.locked(s,planned)
        actor = s.get(User,UUID(p.root_spec["initiator_id"]))
        token = actor_id.set(actor.id)
        try:
            for n in range(2):
                revised,_ = delivery.request_revision(s,s.get(db.ResultVersion,base_id),p,actor,
                                                     {"content":f"补充分析 {n}"},str(uuid4()))
                revisions.append(revised.id)
                s.commit()
        finally:
            actor_id.reset(token)
    at_allocation = Event()
    def publish(s, ident):
        plan = root.locked(s,ident)
        # Each revision already owns a distinct process and a distinct PlanRun.
        owner = root.claim(s,ident)
        _,run = root.guard(s,owner)
        return delivery.add_version(s,plan,run,ResultBody(summary="修订方法"))[0]
    def second():
        with factory() as s:
            def on_sql(conn,cursor,sql,params,ctx,many):
                if ("FOR UPDATE" in sql and str(planned) in str(params)) or "INSERT INTO result_versions" in sql:
                    at_allocation.set()
            event.listen(s.connection(),"before_cursor_execute",on_sql)
            row = publish(s,revisions[1])
            s.commit()
            return row.version,row.parent_id
    with ThreadPoolExecutor(1) as pool, factory() as first:
        row = publish(first,revisions[0])
        future = pool.submit(second)
        try:
            assert at_allocation.wait(8)
        finally:
            first.commit()
        assert (row.version,row.parent_id) == (2,base_id)
        assert future.result(timeout=8) == (3,base_id)
