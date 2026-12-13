"""Application events and scope contracts in the isolated PostgreSQL/Redis stack."""
import asyncio
import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select


from finance_multiagent.application.api import operations
from finance_multiagent.application.api import threads
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.events import cursors as cursor
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.operations import notifications
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.accounts.auth import actor_id

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated application tests required")


def test_notification_history_keeps_failed_and_recovered_attempts_and_reads(factory,planned):
    with factory() as session:
        plan=session.get(Plan,planned)
        uid=UUID(plan.root_spec["initiator_id"])
    marker=actor_id.set(uid)
    try:
        with factory() as session:
            snap=operations.notification_snapshot(session)
            assert snap["unread_count"]==0
            session.rollback()
            export={"export_id":encode_id("ex",uuid4()),"format":"pdf","required":True,"attempt":1}
            for kind,fields in [("plan.succeeded",{}),("task.succeeded",{}),("export.failed",export),
                                ("export.failed",export),("export.completed",{**export,"attempt":2})]:
                root.emit(session,planned,kind,fields)
                session.commit()
            notices=list(session.scalars(select(notifications.Notification).where(notifications.Notification.user_id==uid)
                                          .order_by(notifications.Notification.user_seq)))
            assert [row.title for row in notices]==["PDF 文件生成失败","PDF 文件已生成"]
            read=operations.mark_read({"ids":[encode_id("ntf",notices[0].id)]},session)
            assert read=={"updated":1}
            after=operations.notification_snapshot(session)
            assert after["unread_count"]==1
            assert cursor.decode(after["event_cursor"],"notifications",uid,None,uid)==snap["snapshot_seq"]+3
            assert [event.type for event in session.scalars(select(notifications.NotificationEvent)
                .where(notifications.NotificationEvent.user_id==uid).order_by(notifications.NotificationEvent.seq))]==[
                "notification.created","notification.created","notification.updated"]
            assert session.get(Plan,planned).execution_status=="PENDING"
            notifications.set_preferences(session,uid,0,{"exports":False})
            session.commit()
            root.emit(session,planned,"export.failed",{**export,"attempt":3});session.commit()
            assert operations.unread_count(session)=={"count":1}
            with pytest.raises(DomainError) as stale:
                notifications.set_preferences(session,uid,0,{"exports":True})
            assert stale.value.code=="stale_version"
    finally:
        actor_id.reset(marker)


def test_thread_research_stays_in_scope_and_records_plan_supplement(factory,planned):
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.accounts.auth import hash_password
    from finance_multiagent.application.conversations.threads import create_thread

    password="s7-isolated-http"
    with factory() as session:
        plan=session.get(Plan,planned)
        uid=UUID(plan.root_spec["initiator_id"])
        owner=session.get(User,uid)
        owner.password_hash=hash_password(password)
        stranger=User(id=uuid4(),email=f"{uuid4()}@test.invalid",display_name="Other",password_hash=owner.password_hash)
        session.add(stranger)
        email,other=owner.email,stranger.email
        mark=actor_id.set(uid)
        try:
            thread,_=create_thread(session,{"workspace_id":encode_id("ws",plan.workspace_id),"title":"S7 fixture"},"fixture",None)
            plan=session.get(Plan,planned)
            plan.origin_thread_id=threads._thread(session,owner,thread["id"]).id
            session.flush()
            root.emit(session,planned,"plan.changed",{"reason":"fixture"})
            session.commit()
        finally:
            actor_id.reset(mark)

    async def verify():
        transport=httpx.ASGITransport(app=app)
        base=f"/api/v1/threads/{thread['id']}"
        async with httpx.AsyncClient(transport=transport,base_url="https://test") as client:
            login=await client.post("/api/v1/auth/login",json={"email":email,"password":password})
            assert login.status_code==200,login.text
            client.headers["x-csrf-token"]=login.json()["csrf_token"]
            scoped=await client.get(base+"/research")
            assert scoped.status_code==200,scoped.text
            values=scoped.json()
            assert [item["id"] for item in values["items"]]==[encode_id("pl",planned)]
            assert values["snapshot_seq"]>=1
            signed=await client.get(base+"/snapshot")
            assert signed.json()["event_cursor"]==values["event_cursor"]
            wrong=await client.get("/api/v1/notifications/events",params={"cursor":values["event_cursor"]})
            assert wrong.status_code==400,wrong.text
            body={"plan_id":encode_id("pl",planned),"content":"补充样例指标","client_msg_id":"s7-supplement"}
            submitted=await client.post(base+"/steer",json=body)
            assert submitted.status_code==202,submitted.text
            reopened=await client.post(base+"/steer",json=body)
            assert reopened.json()==submitted.json()
            listing=await client.get("/api/v1/plans/"+body["plan_id"]+"/supplements")
            assert listing.json()["items"][0]["application_status"]=="received"
        async with httpx.AsyncClient(transport=transport,base_url="https://test") as client:
            await client.post("/api/v1/auth/login",json={"email":other,"password":password})
            assert (await client.get(base+"/research")).status_code==404
            assert (await client.get(base+"/snapshot")).status_code==404

    asyncio.run(verify())
