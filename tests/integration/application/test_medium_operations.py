"""Cross-transaction regression cases for scheduling, pagination and external cleanup."""
import os
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.accounts.auth import actor_id

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated PostgreSQL required")


def test_list_does_not_lock_research_and_idle_wait_does_not_schedule(factory, planned):
    from finance_multiagent.application.api import planning
    from finance_multiagent.application.research.root_worker import scheduler_candidates
    with factory() as writer, factory() as reader:
        plan = root.locked(writer, planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            reader.execute(text("SET LOCAL lock_timeout='300ms'"))
            page = planning.listing(workspace_id=encode_id("ws",plan.workspace_id),s=reader)
            assert page["items"][0]["task_summary"]["total"] == 0
            assert page["items"][0]["execution_status"] == "PENDING"
            owner = root.claim(writer,planned)
            root.wait(writer,owner,"needs_attention")
            plan.orchestration = {**plan.orchestration,"routing":"clarify"}
            writer.flush()
            query = scheduler_candidates().where(Plan.id==planned)
            assert writer.scalar(query) is None
            from finance_multiagent.infrastructure.persistence.models.planning import Supplement
            from finance_multiagent.shared.clock import now
            item = Supplement(id=uuid4(),plan_id=planned,user_id=UUID(plan.root_spec["initiator_id"]),
                content="补充目标",file_refs=[],status="received",created_at=now())
            writer.add(item)
            writer.flush()
            assert writer.scalar(query) == planned
            plan.orchestration = {**plan.orchestration,"clarification_ids":[str(item.id)]}
            writer.flush()
            assert writer.scalar(query) is None
        finally:
            actor_id.reset(marker)


def test_results_cursor_keeps_ties_and_filters(factory,planned):
    from finance_multiagent.application.api import delivery
    from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.application.delivery.results.quality import Claim
    from integration.application.test_s6_runtime import close
    body = ResultBody(summary="待核对",claims=[Claim(key="value",kind="fact",text="金额",value="8",evidence=["ev_"+uuid4().hex])])
    ids = [close(factory,planned,body)[0] for _ in range(2)]
    with factory() as session:
        first, second = [session.get(ResultVersion,i) for i in ids]
        second.created_at = first.created_at
        session.flush()
        plan = session.get(Plan,planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            params = dict(plan_id=encode_id("pl",planned),limit=1,s=session)
            latest = delivery.listing(**params)
            older = delivery.listing(**params,cursor=latest["next_cursor"])
            assert [page["items"][0]["id"] for page in (latest,older)] == [
                encode_id("rv",i) for i in sorted(ids,reverse=True)]
            assert older["next_cursor"] is None
        finally:
            actor_id.reset(marker)


def test_storage_cleanup_retries_in_new_session_and_preserves_neighbor(factory,monkeypatch):
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.application.workspaces import service as workspaces
    from finance_multiagent.application.workspaces import cleanup as storage_recovery
    target = uuid4()
    storage,bucket = object_store(),bucket_name()
    if not storage.bucket_exists(bucket):
        storage.make_bucket(bucket)
    key = "recovery/"+target.hex
    for name in (key,key+"-neighbor"):
        storage.put_object(bucket,name,BytesIO(b"data"),4)
    schedule = text("UPDATE storage_reclamations SET due_at='2000-01-01' WHERE target_id=:id")
    with factory.begin() as session:
        storage_recovery.enqueue(session,target,"workspace_objects",{"uris":["s3://"+bucket+"/"+key]})
        session.execute(schedule,{"id":target})
    with monkeypatch.context() as patch:
        def offline(*args):
            raise ConnectionError("temporary")
        patch.setattr(workspaces,"purge_object_store",offline)
        with factory() as session:
            assert storage_recovery.process_one(session)
    with factory.begin() as session:
        assert session.execute(text("SELECT attempts,last_error FROM storage_reclamations WHERE target_id=:id"),
                               {"id":target}).one() == (1,"ConnectionError")
        session.execute(schedule,{"id":target})
    with factory() as session:
        assert storage_recovery.process_one(session)
        assert not session.scalar(text("SELECT count(*) FROM storage_reclamations WHERE target_id=:id"),{"id":target})
    assert [o.object_name for o in storage.list_objects(bucket,prefix=key)] == [key+"-neighbor"]


def test_archive_delete_registers_storage_work_before_acknowledgement(factory,tmp_path,monkeypatch):
    import asyncio
    from pathlib import Path
    import httpx
    from finance_multiagent.composition.bootstrap import seed_local_user
    from finance_multiagent.infrastructure.persistence.models.models import File
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.workspaces import cleanup as storage_recovery
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.infrastructure.storage.objects import bucket_name

    monkeypatch.setenv("FMA_AUTH_MODE","local")
    monkeypatch.setenv("WORKSPACE_DATA_ROOT",str(tmp_path))
    seed_local_user()
    store = object_store()
    if not store.bucket_exists(bucket_name()):
        store.make_bucket(bucket_name())
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test/api/v1/") as client:
            response = await client.post("workspaces",json={"name":str(uuid4())})
            response.raise_for_status()
            ws = response.json()["id"]
            response = await client.post("files",data={"workspace_id":ws},files={"file":("read.txt",b"content","text/plain")})
            response.raise_for_status()
            with factory() as session:
                path = Path(session.get(File,decode_id("file",response.json()["id"])).storage_uri)
            (await client.post("workspaces/"+ws+"/archive")).raise_for_status()
            removed = await client.delete("workspaces/"+ws)
            assert removed.status_code == 202 and removed.json()["storage_cleanup"] == "queued", removed.text
            return decode_id("ws",ws),path
    target,path = asyncio.run(exercise())
    with factory.begin() as session:
        assert session.get(Workspace,target) is None and path.exists()
        assert session.execute(text("UPDATE storage_reclamations SET due_at='1990-01-01' WHERE target_id=:id"),
                               {"id":target}).rowcount == 3
    for _ in range(3):
        with factory() as session:
            assert storage_recovery.process_one(session)
    with factory() as session:
        assert not session.scalar(text("SELECT count(*) FROM storage_reclamations WHERE target_id=:id"),{"id":target})
    assert not path.exists()
