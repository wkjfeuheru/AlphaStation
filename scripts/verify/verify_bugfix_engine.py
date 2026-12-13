"""Verify scheduler, terminal transitions, SSE and idempotency in a disposable Compose project.

Run on stdin in the project's job-worker. Uses a new workspace and test records.
"""
import asyncio
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import httpx
from sqlalchemy import func, select, text

from finance_multiagent.harness.runtime.invocations import InvocationIdentity
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import TurnEvent
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import tools as research
from finance_multiagent.application.research import plans
from finance_multiagent.application.conversations import runner
from finance_multiagent.shared.clock import now
from finance_multiagent.application.research.task_worker import claim


API = "http://api:8000/api/v1"


def create_thread(client, workspace, title):
    response = client.post("/threads", json={"workspace_id": workspace, "title": title})
    response.raise_for_status()
    return response.json()["id"]


def delegated_plan(workspace, *, has_input=False):
    return {
        "workspace_id": workspace,
        "source": "delegated",
        "mode_rationale": "隔离验收",
        "inputs": {"source": "fixture"} if has_input else {},
        "evaluator_task_key": "evaluate",
        "tasks": [{
            "task_key": "evaluate",
            "kind": "agent",
            "profile": "leader",
            "tool_grant": {"capabilities": []},
            "input_bindings": {"source": {"kind": "plan_input", "name": "source"}},
            "outputs_spec": {"verdict": "json"},
        }],
    }


def verify_binding(workspace):
    # Inspect typed input resolution in PostgreSQL before releasing either plan to the worker.
    with session_factory()() as db:
        bad = plans.create(db, delegated_plan(workspace))
        good = plans.create(db, delegated_plan(workspace, has_input=True))
        bad.status = good.status = "running"
        counts = Counter()
        assert claim(db, bad, counts) == []
        task, = plans.task_rows(db, bad)
        assert (task.status, task.last_error) == ("FAILED", "binding_invalid")
        (job,) = claim(db, good, counts)
        assert job[0] == good.id
        db.rollback()
    print("PASS B04 typed binding errors stop only the affected plan", flush=True)


def insert_running_turn(workspace, thread):
    stamp = now()
    turn = Turn(
        id=new_uuid(), workspace_id=decode_id("ws", workspace), thread_id=decode_id("th", thread),
        seq=1, status="running", input_json={"kind": "text", "content": "隔离验收", "attachments": []},
        created_at=stamp, started_at=stamp, heartbeat_at=stamp, lease_token=uuid4(),
    )
    with session_factory()() as db:
        db.add(turn)
        db.commit()
    return turn


def verify_terminal_race(client, workspace):
    thread = create_thread(client, workspace, "取消与完成并发验收")
    turn = insert_running_turn(workspace, thread)
    barrier = Barrier(2, timeout=5)

    def complete():
        with session_factory()() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            runner._succeed(db, turn, "验收回答", {}, None, turn.lease_token)

    def cancel():
        barrier.wait()
        return client.post(f"/threads/{thread}/cancel", json={"turn_id": encode_id("tu", turn.id)})

    with ThreadPoolExecutor(2) as pool:
        finishing, cancelling = pool.submit(complete), pool.submit(cancel)
        response = cancelling.result(timeout=12)
        finishing.result(timeout=12)
    assert response.status_code in (200, 409), response.text
    if response.status_code == 409:
        assert response.json()["error"]["code"] == "turn_not_running", response.text
    expected = ("cancelled", "turn.cancelled") if response.status_code == 200 else ("succeeded", "turn.completed")
    with session_factory()() as db:
        terminal = list(db.scalars(select(TurnEvent).where(TurnEvent.turn_id == turn.id)))
        assert (db.get(Turn, turn.id).status, terminal[0].type) == expected and len(terminal) == 1
    print("PASS B09 concurrent cancellation/completion commits exactly one terminal transition", flush=True)


def verify_replay(client, workspace):
    thread = create_thread(client, workspace, "事件回放验收")
    thread_id, ws_id = decode_id("th", thread), decode_id("ws", workspace)
    with session_factory()() as db:
        db.add_all([
            TurnEvent(
                id=new_uuid(), workspace_id=ws_id, thread_id=thread_id, thread_seq=seq,
                type="turn.completed", payload={"seq": seq}, created_at=now(),
            )
            for seq in range(1, 406)
        ])
        db.commit()

    def publish_with_gap():
        with session_factory()() as db:
            lock_thread(db, thread_id)
            appended = [
                append_event(db, workspace_id=ws_id, thread_id=thread_id, turn_id=None,
                             event_type="turn.completed", fields={})
                for _ in range(4)
            ]
            db.commit()
        # Simulate two lost notifications and one duplicate through actual Redis Pub/Sub.
        for fields in (appended[2], appended[2], appended[3]):
            publish_thread(thread_id, "turn.completed", fields, persistent=True)

    ids = []
    with client.stream("GET", f"/threads/{thread}/events", headers={"Last-Event-ID": "0"}, timeout=6) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("id: "):
                continue
            ids.append(int(line.removeprefix("id: ")))
            if ids[-1] == 405:
                publish_with_gap()
            if ids[-1] == 409:
                break
    assert ids == list(range(1, 410)), ids
    print("PASS B19 405 historical events drain immediately; Redis gaps and duplicates reconcile", flush=True)


def verify_receipts(client, workspace):
    body = {"workspace_id": workspace, "title": "线程幂等验收"}
    headers = {"Idempotency-Key": uuid4().hex}
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: client.post("/threads", json=body, headers=headers), range(2))
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    assert first.json() == second.json()
    assert first.headers["Location"] == second.headers["Location"]
    assert sum(r.headers.get("Idempotent-Replay") == "true" for r in (first, second)) == 1
    conflict = client.post("/threads", json={**body, "title": "另一标题"}, headers=headers)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"

    thread = first.json()["id"]
    turn = insert_running_turn(workspace, thread)
    args = delegated_plan(workspace)
    args["execution_mode"] = args.pop("source")
    args.pop("workspace_id")
    request = SimpleNamespace(logical_id="acceptance-call-id")

    def invoke(arguments):
        tool = research.make_plan_tool(turn, lambda: False)
        async def handler(_request):
            return tool.invoke(arguments)
        return json.loads(asyncio.run(InvocationIdentity().wrap_tool_call(request, handler)))

    a, b = invoke(args), invoke(args)
    assert a == b and a["ok"], (a, b)
    assert invoke({**args, "mode_rationale": "不同请求"})["error"] == "idempotency_conflict"
    with session_factory()() as db:
        assert db.scalar(select(func.count()).select_from(Plan).where(Plan.origin_thread_id == turn.thread_id)) == 1
        runner._terminal(db, turn, "cancelled", "结束测试夹具", "cancelled", turn.lease_token)
    print("PASS B23 concurrent HTTP and repeated provider calls each create one resource", flush=True)


def main():
    with httpx.Client(base_url=API, timeout=10, trust_env=False) as client:
        created = client.post("/workspaces", json={"name": "引擎隔离验收-" + uuid4().hex[:10]})
        created.raise_for_status()
        workspace = created.json()["id"]
        verify_binding(workspace)
        verify_terminal_race(client, workspace)
        verify_replay(client, workspace)
        verify_receipts(client, workspace)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()

