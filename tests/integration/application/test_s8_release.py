"""Release drain and resumption against a dedicated, clean PostgreSQL fixture."""
import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text


from finance_multiagent.composition.bootstrap import seed_local_user
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.operations import release as release_control
from finance_multiagent.application.research import root_state as root_execution
from finance_multiagent.application.conversations.runner import claim_turn

pytestmark = pytest.mark.skipif(os.getenv("FMA_S8_TEST") != "1", reason="dedicated release database required")


def test_release_fences_new_ingress_and_recovers_only_confirmed_work(factory, planned, monkeypatch):
    from finance_multiagent.composition.web import app

    monkeypatch.setenv("FMA_RELEASE_CONTROL", "1")
    monkeypatch.setenv("FMA_AUTH_MODE", "local")
    seed_local_user()

    def change(mode, version):
        with factory.begin() as db:
            return release_control.inspect(db, mode=mode, expected_version=version)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            workspace = await client.post("/api/v1/workspaces", json={
                "name": "S8 gate",
            })
            assert workspace.status_code == 201, workspace.text
            workspace_id = workspace.json()["id"]
            thread = await client.post("/api/v1/threads", json={"workspace_id": workspace_id})
            assert thread.status_code == 201
            path = "/api/v1/threads/" + thread.json()["id"] + "/messages"
            message = {"content": "排空前接受的样例", "client_msg_id": "s8-pre-drain"}
            accepted = await client.post(path, json=message)
            assert accepted.status_code == 202
            turn_id = decode_id("tu", accepted.json()["turn_id"])

            with factory() as in_flight, factory() as operator:
                assert release_control.admits_new(in_flight)
                with pytest.raises(DomainError) as locked:
                    release_control.inspect(operator, mode="draining", expected_version=1)
                assert locked.value.code == "release_busy" and locked.value.retryable

            assert change("draining", 1)["mode"] == "draining"
            denied = await client.post(path, json={**message, "client_msg_id": "s8-new"})
            assert denied.status_code == 503 and denied.json()["error"]["code"] == "release_in_progress"
            denied = await client.post("/api/v1/plans", json={
                "workspace_id": workspace_id, "objective": "需要开始全新的研究",
            })
            assert denied.status_code == 503 and denied.headers["retry-after"] == "5"
            repeated = await client.post(path, json=message)
            assert repeated.status_code == 202 and repeated.json() == accepted.json()
            assert (await client.get(path)).status_code == 200

            with pytest.raises(DomainError) as busy:
                change("sealed", 2)
            assert busy.value.details["blockers"]["turns"]["count"] == 1
            with factory() as db:
                assert claim_turn(db, turn_id, uuid4()) == turn_id
                accepted_turn = db.get(Turn, turn_id)
                release_control.require_admission(db, turn=accepted_turn)
                accepted_turn.status = "cancelled"
                db.commit()

            with factory.begin() as db:
                identity = root_execution.claim(db, planned)
                assert identity
                call = root_execution.begin_call(db, identity, "s8-opaque", "fixture.read", {})
                assert call
                db.execute(text("UPDATE tool_invocations SET status='unknown' WHERE plan_id=:id"), {"id": planned})
                plan = db.get(Plan, planned)
                root_execution.transition(db, plan, "WAITING", reason="unknown_call")
            with pytest.raises(DomainError) as ambiguous:
                change("sealed", 2)
            assert ambiguous.value.details["blockers"]["tool_invocations"]["count"] == 1

            with factory.begin() as db:
                # Fixture models an operator who has already reconciled the external outcome.
                db.execute(text("UPDATE tool_invocations SET status='failed' WHERE plan_id=:id"), {"id": planned})
            from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
            from finance_multiagent.shared.clock import now
            core_id = uuid4()
            with factory.begin() as db:
                db.add(WorkspaceToolCall(id=core_id, workspace_id=db.get(Plan, planned).workspace_id,
                    scope="release-probe", call_key="probe", tool="write", args_hash="probe", status="prepared",
                    state={"plan_id": str(planned)}, created_at=now()))
            with pytest.raises(DomainError) as pending_core:
                change("sealed", 2)
            assert pending_core.value.details["blockers"]["core_tools"]["count"] == 1
            with factory.begin() as db:
                db.get(WorkspaceToolCall, core_id).status = "failed"
            sealed = change("sealed", 2)
            assert sealed["held_research"]["sample"][0]["held"]
            assert sealed["held_research"]["sample"][0]["budget"]["tool_calls"]["remaining"] == 99
            assert (await client.post(path, json={**message, "client_msg_id": "s8-sealed"})).status_code == 503
            with factory() as db:
                assert not release_control.permit_work(db)
            assert change("draining", 3)["mode"] == "draining"
            assert change("open", 4)["mode"] == "open"
            with factory.begin() as db:
                assert not release_control.permit_work(db, plan_id=planned)
                with pytest.raises(DomainError) as held:
                    root_execution.resume(db, planned)
                assert held.value.code == "release_in_progress"
            with factory.begin() as db:
                assert release_control.release_research(db, planned, 5)["released"]
            with factory.begin() as db:
                assert release_control.permit_work(db, plan_id=planned)
                assert db.get(Plan, planned).execution_status == "WAITING"

    asyncio.run(exercise())
