"""Real PostgreSQL, MinIO and Qdrant contracts with bounded provider fixtures."""
from datetime import timedelta
import json
import os
from uuid import UUID,uuid4

import httpx
import pytest
from sqlalchemy import select,text


pytestmark = pytest.mark.skipif(os.getenv("FMA_S5_TEST") != "1",reason="requires the isolated S5 stack")


def scope(factory,plan):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    with factory() as s:
        row = s.get(Plan,plan)
        return row.workspace_id,UUID(row.root_spec["initiator_id"])


def test_memory_interrupted_publication_version_and_scope(factory,planned,monkeypatch):
    from finance_multiagent.infrastructure.storage import embedding
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.research import memory as memory
    from finance_multiagent.shared.clock import now

    workspace,actor = scope(factory,planned)
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY","1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES",str(workspace))
    sent = []
    def request(req):
        value = json.loads(req.content)["input"][0]
        sent.append(value)
        return httpx.Response(200,json={"model":"text-embedding-v4",
            "data":[{"index":0,"embedding":[.15]*63+[.2]}]})
    sample = embedding.DashScope(embedding.DEFAULT_URL,"fixture",dimensions=64,transport=httpx.MockTransport(request))
    monkeypatch.setattr(embedding,"provider",lambda:sample)
    source = uuid4()
    with factory() as s:
        row = memory.write_preference(s,workspace,actor,"response.language",{"text":"长期使用中文"},source,expected=0)
        assert row.content["text"] == "长期使用中文"
        job = memory.enqueue(s,workspace=workspace,actor=actor,source_event=source,kind="experience",
                              content="使用同比去除季节性影响",source={"fixture":True})
        assert memory.enqueue(s,workspace=workspace,actor=actor,source_event=source,kind="experience",
                              content="使用同比去除季节性影响",source={"fixture":True}).id == job.id
        s.commit()
    original = memory.Vectors.publish
    monkeypatch.setattr(memory.Vectors,"publish",lambda *_: (_ for _ in ()).throw(DomainError("memory_unavailable","fixture")))
    assert memory.process_one()
    with factory() as s:
        assert s.get(MemoryHead,job.logical_id) is None
        row = s.get(MemoryJob,job.id)
        assert row.status == "pending"
        row.available_at = now()-timedelta(seconds=1)
        s.commit()
    monkeypatch.setattr(memory.Vectors,"publish",original)
    assert memory.process_one()
    assert memory.semantic_lookup(workspace,uuid4(),"季节性") == []
    original, = memory.semantic_lookup(workspace,actor,"季节性")
    assert original["revision"]==1 and original["text"].startswith("使用同比")
    with factory() as s:
        head = s.get(MemoryHead,job.logical_id)
        historical_point = head.point_id
        corrected = memory.enqueue(s,workspace=workspace,actor=actor,source_event=uuid4(),kind="experience",
              content="先核验期间口径，再比较同比",source={"fixture":True},logical=head.logical_id,expected=1)
        s.commit()
    assert memory.semantic_lookup(workspace,actor,"季节性")[0]["revision"]==1
    assert memory.process_one()
    second, = memory.semantic_lookup(workspace,actor,"季节性")
    assert second["revision"]==2 and second["text"].startswith("先核验")
    from finance_multiagent.shared.ids import encode_id
    required, = memory.required_memory(workspace,actor,[encode_id("mem",job.logical_id)])
    assert required["revision"]==2
    with pytest.raises(DomainError,match="所需记忆"):
        memory.required_memory(workspace,actor,[encode_id("mem",uuid4())])
    recalled = memory.refresh_recalled(workspace,actor,[original])
    assert [item["kind"] for item in recalled] == ["preference"]
    assert recalled[0]["text"] == "长期使用中文"
    with factory() as s:
        assert s.get(MemoryJob,corrected.id).status=="published"
        assert memory.Vectors(sample.collection).read(historical_point)["revision"]==1
        items, unavailable = memory.list_vectors(s, workspace)
        assert not unavailable and [(item["revision"],item["text"]) for _,item in items] == [(2,second["text"])]
        from finance_multiagent.application.api.knowledge import list_experiences, get_preferences
        from finance_multiagent.application.accounts.auth import actor_id
        def offline(*args):
            raise DomainError("memory_unavailable","offline")
        monkeypatch.setattr(memory.Vectors,"read_many",offline)
        marker = actor_id.set(actor)
        try:
            page = list_experiences(encode_id("ws",workspace),s)
            prefs = get_preferences(encode_id("ws",workspace),s)
        finally:
            actor_id.reset(marker)
        assert page["vector_status"] == "unavailable"
        assert [p["content"] for p in prefs["items"]] == ["长期使用中文"]
    assert sent


def test_authorized_iwencai_evidence_and_expiry(factory,planned,monkeypatch):
    from finance_multiagent.application.workspaces.knowledge_requests import Policy
    from finance_multiagent.application.sources.service import SourceService
    from finance_multiagent.application.sources.service import read_provenance_result
    from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.infrastructure.persistence.models.models import Connector
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.application.workspaces import knowledge_cleanup
    from finance_multiagent.shared.clock import now

    workspace,_ = scope(factory,planned)
    monkeypatch.setenv("FMA_S5_DATA_ENABLED","1")
    ident = uuid4()
    definition = [{"name":"search_reports","input_schema":{"type":"object"}}]
    with factory() as s:
        s.execute(text("""INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,
           discovered_tools,enabled_tools,created_by) VALUES
           (:id,'iwencai','test','mcp','streamable_http','http://fixture.invalid/mcp',
            CAST(:definition AS jsonb),'["search_reports"]','test')"""),
            {"id":ident,"definition":json.dumps(definition)})
        s.commit()
    hits = [{"id":"hit-1","source":"研究所甲","summary":"摘要一","fulltext":"仅供测试的未授权全文","start_page":4,
             "end_page":4,"source_version":"v1"},
            {"id":"hit-2","source":"研究所乙","summary":"摘要二","start_page":0,"end_page":0}]
    registry = SourceService()
    calls = []
    def fetch(*args):
        calls.append(args)
        return {"data":hits}
    monkeypatch.setattr(registry,"_upstream",fetch)

    def request(session, *, fresh=False, cutoff=None):
        return registry.call(session,fresh=fresh,connector_name="iwencai",original_name="search_reports",
            params={"query":"测试样本",**({"as_of":cutoff} if cutoff else {})},workspace_id=workspace,turn_id=None,plan_id=planned,task_run_id=None,agent="leader")
    try:
        with factory() as s:
            with pytest.raises(DomainError,match="授权"):
                request(s)
        assert calls == []
        with factory() as s:
            connector = s.get(Connector,ident)
            body = Policy(source="iwencai",tool="search_reports",schema_hash=evidence.schema_hash(connector,"search_reports"),
                basis="TEST-S5-FIXTURE-ONLY",expected_version=0,valid_until=now()+timedelta(days=1),read=True,
                retention="excerpt",retention_days=1,provider="fixture provider",ttl_seconds=30)
            evidence.register(s,workspace,connector,body.tool,body)
            s.commit()
        with factory() as s:
            result = request(s)
            assert len(result["evidence_ids"])==2 and len(calls)==1
            assert "未授权全文" not in json.dumps(result,ensure_ascii=False)
            pid = decode_id("prv",result["provenance_id"])
            rows = list(s.scalars(select(EvidenceItem).where(EvidenceItem.provenance_id==pid)
                                  .order_by(EvidenceItem.ordinal)))
            assert rows[0].metadata_json["locator"]["json_pointer"]=="/data/0"
            assert "start_page" not in rows[1].metadata_json["locator"]
            assert evidence.access_state(s,pid,"export")=="restricted"
            cached = request(s)
            assert cached["cache_hit"] and cached["fetched_at"]==result["fetched_at"] and len(calls)==1
            assert cached["evidence_ids"]!=result["evidence_ids"]
            from finance_multiagent.application.research import admission as research_admission
            from finance_multiagent.application.research import routing as request_router
            from finance_multiagent.application.research import root_state as root_execution
            plan = root_execution.locked(s,planned)
            for dynamic,program in [(False,False),(True,False),(False,True),(True,True)]:
                for objective,refresh in [("按最新披露取样", True),("允许使用缓存",False)]:
                    route=request_router.route(objective,capabilities=request_router.MODES,classify=lambda _: {
                        "intent":"research","scope":{},"completion":"摘要","dynamic":dynamic,"programmatic":program,
                        "missing":[],"reason":"样例"})
                    research_admission.record_decision(s,plan,route,purpose_input=objective)
                    before=len(calls)
                    response=request(s,fresh=plan.orchestration["constraints"]["fresh"])
                    assert response["cache_hit"] is (not refresh) and len(calls)==before+int(refresh)
                objective="截至2023-12-31的最新披露"
                historical=request_router.route(objective,capabilities=request_router.MODES,classify=lambda _: {
                    "intent":"research","scope":{"as_of":"2023-12-31"},"completion":"历史摘要","dynamic":dynamic,
                    "programmatic":program,"missing":[],"reason":"按披露日"})
                research_admission.record_decision(s,plan,historical,purpose_input=objective)
                assert plan.orchestration["constraints"]["fresh"] is False
                first=request(s,cutoff="2023-12-31")
                repeated=request(s,cutoff="2023-12-31")
                assert repeated["cache_hit"] and repeated["fetched_at"]==first["fetched_at"]
                assert first["as_of"] is None and first["provenance_id"]!=repeated["provenance_id"]
            access = s.get(ProvenanceAccess,pid,with_for_update=True)
            access.expires_at = now()-timedelta(seconds=1)
            s.commit()
        with factory() as s:
            row = s.get(ProvenanceRecord,pid)
            with pytest.raises(DomainError):
                read_provenance_result(s,row)
            knowledge_cleanup.schedule_expired(s)
        # Other tests may have queued their own expired receipts first.
        for _ in range(100):
            with factory() as s:
                if s.get(ProvenanceAccess, pid).state == "purged":
                    break
            assert knowledge_cleanup.process_one()
        with factory() as s:
            parent = s.get(ProvenanceRecord,pid)
            assert parent.raw_result is None and parent.snippet is None
            assert s.get(ProvenanceAccess,pid).state=="purged"
            assert s.scalar(select(CleanupJob).where(CleanupJob.target_id==pid)).state=="succeeded"
            rendered = evidence.public_item(s,s.get(EvidenceItem,rows[0].id))
            assert rendered["availability"]=="expired" and "excerpt" not in rendered
    finally:
        with factory() as s:
            s.execute(text("DELETE FROM connectors WHERE id=:id"),{"id":ident})
            s.commit()


def test_context_rebuild_uses_live_plan_and_persists_fenced_snapshot(factory,planned,monkeypatch):
    from support.native_fixtures import ScriptedModel as FakeListChatModel
    class ToolAwareFakeModel(FakeListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self
    from finance_multiagent.harness.core.messages import HumanMessage
    from finance_multiagent.harness.core.messages import AIMessage
    from support.native_fixtures import MemoryCheckpoints as InMemorySaver

    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.infrastructure.persistence.models.knowledge import ContextSnapshot
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER

    monkeypatch.setenv("FMA_S5_CONTEXT_LIMIT","12000")
    with factory() as s:
        root = root_execution.claim(s,planned)
        s.commit()
    token = ROOT_OWNER.set(root)
    try:
        answer,_,_ = run_agent(mode="task",tools=[],checkpoint_thread=str(uuid4()),
            user_text="请继续当前研究",history=[HumanMessage("陈旧资料"*16000),AIMessage("旧回答")],
            on_token=lambda *_:None,should_stop=lambda:False,model=ToolAwareFakeModel(responses=["已重建"]),
            saver=InMemorySaver())
        assert answer=="已重建"
    finally:
        ROOT_OWNER.reset(token)
    with factory() as s:
        snapshot = s.scalar(select(ContextSnapshot).where(ContextSnapshot.plan_id==planned))
        assert snapshot.status=="rebuilt" and snapshot.payload["plan_version"]==1
        assert "陈旧资料" not in json.dumps(snapshot.payload,ensure_ascii=False)


def test_file_binding_parsing_archive_and_deletion_protection(factory,planned,tmp_path,monkeypatch):
    from io import BytesIO

    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.workspaces import knowledge_cleanup
    from finance_multiagent.application.workspaces import files
    from finance_multiagent.application.workspaces import knowledge as research_files
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.shared.clock import now

    workspace,actor = scope(factory,planned)
    monkeypatch.setenv("WORKSPACE_DATA_ROOT",str(tmp_path))
    marker = actor_id.set(actor)
    try:
        with factory() as s:
            plan = s.get(Plan,planned,with_for_update=True)
            first = files.upload_file(s,encode_id("ws",workspace),None,"sample.csv","text/csv",
                    BytesIO("项目,金额\n甲,12\n乙,14".encode()),"s5-fixture",plan=plan)
            asset,file = research_files.promote(s,workspace,actor,first["id"],first["sha256"])
            rec,rows = research_files.parse(s,plan,first["id"])
            assert rec.status=="ready" and rows[1].metadata_json["locator"]=={"row":2}
            asset.archived_at = now()
            assert research_files.search_assets(s,workspace)==[]
            snapshot = knowledge_cleanup.impact(s,file)
            assert snapshot["blocked"]
            with pytest.raises(DomainError,match="仍被"):
                knowledge_cleanup.request_deletion(s,asset,file,snapshot["snapshot"])
            s.commit()
    finally:
        actor_id.reset(marker)


def test_binding_failure_rolls_back_uploaded_file_and_audit(factory, planned, tmp_path, monkeypatch):
    from io import BytesIO
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.workspaces import files
    from finance_multiagent.application.accounts.auth import actor_id

    workspace, actor = scope(factory, planned)
    monkeypatch.setenv("WORKSPACE_DATA_ROOT", str(tmp_path))
    marker = actor_id.set(actor)
    try:
        with factory() as session:
            plan = session.get(Plan, planned, with_for_update=True)
            plan.execution_status = "CANCELLING"
            with pytest.raises(DomainError, match="研究已结束"):
                files.upload_file(session, encode_id("ws", workspace), None, "interrupted.txt", "text/plain",
                                  BytesIO(b"sample"), "failed-binding", plan=plan)
        with factory() as session:
            assert session.scalar(text("SELECT count(*) FROM files WHERE workspace_id=:ws"), {"ws": workspace}) == 0
            assert session.scalar(text("SELECT count(*) FROM outbox WHERE payload->>'request_id'='failed-binding'")) == 0
        assert not any(path.is_file() for path in tmp_path.rglob("*"))
    finally:
        actor_id.reset(marker)


def test_s5_api_persists_preferences_only_for_authenticated_user(factory,planned):
    import asyncio
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.accounts.auth import hash_password

    workspace,actor = scope(factory,planned)
    from finance_multiagent.shared.ids import encode_id
    path="/api/v1/workspaces/"+encode_id("ws",workspace)+"/preferences/response.format"
    password = "s5-fixture-secret-only"
    with factory() as s:
        user = s.get(User,actor)
        user.password_hash = hash_password(password)
        stranger = User(id=uuid4(),email=f"{uuid4()}@test.invalid",display_name="stranger",
                        password_hash=user.password_hash)
        s.add(stranger)
        emails=(user.email,stranger.email)
        s.commit()

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,base_url="https://test") as client:
            login = await client.post("/api/v1/auth/login",json={"email":emails[0],"password":password})
            client.headers["x-csrf-token"]=login.json()["csrf_token"]
            saved = await client.put(path,json={"expected_revision":0,
                "content":"图表保留口径说明","event_id":str(uuid4())})
            assert saved.status_code==200,saved.text
            memory=saved.json()
            assert memory["key"]=="response.format"
            assert (await client.get(path.rsplit("/",1)[0])).json()["items"]==[memory]
            assert (await client.get("/api/v1/memories/"+memory["id"])).json()==memory
            fixed = await client.put(path,json={
                "content":"表格保留口径说明","event_id":str(uuid4()),"expected_revision":1})
            assert fixed.status_code==200 and fixed.json()["revision"]==2,fixed.text
        async with httpx.AsyncClient(transport=transport,base_url="https://test") as client:
            await client.post("/api/v1/auth/login",json={"email":emails[1],"password":password})
            denied = await client.get("/api/v1/memories/"+memory["id"])
            assert denied.status_code==404

    asyncio.run(run())
