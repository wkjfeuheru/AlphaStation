"""S2 contracts against the same isolated database as S1."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import select, text


pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated S1/S2 database required")


def task(key, deps=(), args=None):
    return {"key": key, "kind": "tool", "tool": "market.quote", "objective": key,
            "depends_on": list(deps), "arguments": args or {}}


def test_write_todos_atomic_versions_and_replay(factory, planned):
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.shared.errors import DomainError

    command = {"request_id": "edit-1", "base_version": 1, "reason": "并行取数后汇总",
               "add": [task("a"), task("b"), task("summary", ("a", "b"),
                       {"source": {"from": "a", "port": "result"}})]}
    with factory() as s:
        owner = root.claim(s, planned)
        s.commit()
        first = graph.write_todos(s, owner, command)
        s.commit()
        assert first["plan_version"] == 2
        assert graph.write_todos(s, owner, command) == first
        with pytest.raises(DomainError, match="版本"):
            graph.write_todos(s, owner, {**command, "request_id": "stale"})
        with pytest.raises(DomainError):
            graph.write_todos(s, owner, {**command, "request_id": "cycle", "base_version": 2,
                                         "add": [task("x", ("y",)), task("y", ("x",))]})
        s.rollback()
        assert s.get(Plan, planned).plan_version == 2
        assert set(s.scalars(select(Task.task_key).where(Task.plan_id == planned))) == {"a", "b", "summary"}


def test_invalidated_branch_cannot_publish_late_success(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import branches as branch
    with factory() as s:
        owner = root.claim(s, planned)
        s.commit()
        graph.write_todos(s, owner, {"request_id": "graph", "base_version": 1, "reason": "分支",
                                    "add": [task("a"), task("b"), task("c", ("a",))]})
        s.commit()
        a, b = branch.claim(s, planned, capacity=2, validate=lambda *_: "test-surface")
        s.commit()
        assert {a["task_key"], b["task_key"]} == {"a", "b"}
        running = {a["task_key"]: a, b["task_key"]: b}
        graph.cancel_branch(s, planned, running["a"]["task_id"], reason="停止")
        s.commit()
        branch.finish(s, running["a"], {"result": "late"})
        branch.finish(s, running["b"], {"result": "valid"})
        s.commit()
        by_key = {t.task_key: t.status for t in s.scalars(select(Task).where(Task.plan_id == planned))}
        assert by_key == {"a": "CANCELLED", "b": "SUCCEEDED", "c": "PENDING"}


def test_local_change_waits_for_old_run_and_keeps_independent_work(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import branches as branch
    with factory() as s:
        owner = root.claim(s, planned)
        s.commit()
        graph.write_todos(s, owner, {"request_id":"initial", "base_version":1, "reason":"初始化",
                                    "add":[task('a'), task('b'), task('c', ('a',))]})
        a, b = branch.claim(s, planned, capacity=2, validate=lambda *_: 'surface')
        s.commit()
        amendment = {"request_id":"correction", "base_version":2, "reason":"变更 A 的输入",
                     "update":[task('a', args={'ticker':'new'})]}
        assert graph.write_todos(s, owner, amendment)['status'] == 'waiting_for_cancellation'
        s.commit()
        assert s.get(Task, a['task_id']).status == 'CANCELLING'
        branch.finish(s, a, {'result':'old'})
        branch.finish(s, b, {'result':'still valid'})
        s.commit()
        accepted = graph.write_todos(s, owner, amendment)
        s.commit()
        assert accepted['affected'] == ['a', 'c']
        current = graph.rows(s, root.locked(s, planned))
        assert current['a'].replaces_task_id == a['task_id']
        assert current['c'].task_version == 2
        assert current['b'].current_task_run_id == b['run_id']
        assert s.get(TaskRun, a['run_id']).late_output_ports == {'result':'old'}


def test_minimum_coverage_never_finishes_before_all_started_work_settles(factory, planned):
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import orchestration as planner
    with factory() as s:
        p = root.locked(s, planned)
        group = [{'tasks':['a','b'], 'min_success':1}]
        p.orchestration = {**p.orchestration, 'constraints':{'coverage':group}}
        owner = root.claim(s, planned)
        graph.write_todos(s, owner, {'request_id':'coverage', 'base_version':1, 'reason':'已授权最低覆盖',
                                    'coverage':group, 'add':[task('a'), task('b')]})
        a, b = branch.claim(s, planned, capacity=2, validate=lambda *_: 'surface')
        s.commit()
        branch.finish(s, a, {'result':'ok'})
        assert not planner.ready_to_finish(s, p)
        graph.cancel_branch(s, p.id, b['task_id'], reason='取消未覆盖项')
        assert not planner.ready_to_finish(s, p)
        branch.finish(s, b, {'result':'late'})
        assert planner.ready_to_finish(s, p)


def test_http_route_confirmation_and_supplement_idempotency(factory, planned):
    import asyncio
    import httpx
    from uuid import UUID
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.accounts.auth import hash_password

    with factory() as s:
        plan = s.get(Plan, planned)
        user = s.get(User, UUID(plan.root_spec['initiator_id']))
        user.password_hash = hash_password('isolated-S2-fixture-password')
        email, workspace = user.email, encode_id('ws', plan.workspace_id)
        s.commit()

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://test') as client:
            auth = await client.post('/api/v1/auth/login', json={'email':email,'password':'isolated-S2-fixture-password'})
            client.headers['x-csrf-token'] = auth.json()['csrf_token']
            created = await client.post('/api/v1/plans', json={'workspace_id':workspace, 'objective':'解释ROE', 'requested_mode':'planning'},
                                        headers={'Idempotency-Key':'create'})
            row = created.json()
            assert created.status_code == 201 and row['routing_status'] == 'selected', created.text
            path = f"/api/v1/plans/{row['id']}"
            payload = {'decision_id':row['route_decision_id'], 'mode':'direct'}
            stale = await client.post(path+'/route-confirmation', json=payload, headers={'Idempotency-Key':'stale','If-Match':'9'})
            assert stale.status_code == 409
            ok = await client.post(path+'/route-confirmation', json=payload, headers={'Idempotency-Key':'accept','If-Match':'1'})
            assert ok.status_code == 409, ok.text
            current = (await client.get(path)).json()
            assert current['execution_mode'] == 'planning' and current['plan_version'] == 1
            for _ in range(2):
                accepted = await client.post(path+'/supplements', json={'content':'说明口径'}, headers={'Idempotency-Key':'supplement'})
                assert accepted.status_code == 202
            got = await client.get(path+'/supplements')
            assert len(got.json()['items']) == 1 and got.json()['items'][0]['status'] == 'received'
    asyncio.run(exercise())


def test_turn_admission_uses_original_request_and_steer_stays_on_same_plan(factory, planned):
    import json
    from uuid import UUID
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import Turn
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.conversations.service import steer_turn
    from finance_multiagent.application.research.tools import admit_turn

    thread, turn, lease = uuid4(), uuid4(), uuid4()
    with factory() as s:
        prior = s.get(Plan, planned)
        user = UUID(prior.root_spec['initiator_id'])
        s.execute(text("INSERT INTO threads(id,workspace_id,created_by) VALUES (:t,:w,'fixture')"),
                  {'t':thread, 'w':prior.workspace_id})
        s.execute(text("""INSERT INTO turns(id,workspace_id,thread_id,seq,input_json,status,lease_token,heartbeat_at)
                          VALUES (:id,:w,:t,1,CAST(:input AS jsonb),'running',:lease,now())"""),
                  {'id':turn, 'w':prior.workspace_id, 't':thread, 'lease':lease,
                   'input':json.dumps({'content':'解释ROE', 'initiator_id':str(user)})})
        s.commit()
        turn_row = s.get(Turn, turn)
        first = admit_turn(turn_row)
        assert first['execution_mode'] == 'direct' and admit_turn(turn_row) == first
        root = s.get(Plan, decode_id('pl', first['plan_id']))
        assert root.origin_thread_id == thread and root.inputs['question'] == '解释ROE'
        token = actor_id.set(user)
        try:
            body = {'plan_id':first['plan_id'], 'content':'补充口径'}
            supplement = steer_turn(s, encode_id('th', thread), body, 'fixture-steer', 'test')
            replay = steer_turn(s, encode_id('th', thread), body, 'fixture-steer', 'test')
            assert replay.replay and replay.body == supplement.body
            assert supplement.body['plan_id'] == first['plan_id'] and supplement.body['status'] == 'received'
        finally:
            actor_id.reset(token)



@pytest.mark.parametrize("confirm", [False, True])
def test_only_clarifications_seen_by_accepted_route_are_applied(factory, planned, monkeypatch, confirm):
    from uuid import UUID
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement
    from finance_multiagent.application.research import orchestration as planner
    from finance_multiagent.application.research import controls as controls
    from finance_multiagent.application.research import root_state as root

    requests = [f"约束 {i}" for i in range(6)]
    # A repeat clarification and a restart must preserve the first batch.
    def classify(owner, workspace, payload):
        seen = payload["context"]
        return {"intent": "research", "scope": {}, "completion": "完成研究", "dynamic": True,
                "programmatic": False, "missing": [] if all(r in seen for r in requests) else ["还需澄清"],
                "reason": "依赖用户的约束"}
    monkeypatch.setattr(planner, "_classifier", classify)
    with factory() as s:
        plan = root.locked(s, planned)
        user = s.get(User, UUID(plan.root_spec["initiator_id"]))
        plan.orchestration = {**plan.orchestration, "routing": "clarify",
                              "requested_mode": "direct" if confirm else None}
        root.transition(s, plan, "WAITING", reason="clarify")
        for content in requests[:-1]:
            controls.submit_supplement(s, plan, user, {"content": content})
        assert controls.advance_input(s, plan)
        owner = root.claim(s, planned)
        assert not planner.initial_route(s, plan, owner)
    with factory() as s:
        plan = root.locked(s, planned)
        user = s.get(User, UUID(plan.root_spec["initiator_id"]))
        controls.submit_supplement(s, plan, user, {"content": requests[-1]})
        assert controls.advance_input(s, plan)
        owner = root.claim(s, planned)
        selected = planner.initial_route(s, plan, owner)
        assert selected and plan.orchestration["routing"] == "selected"
        if confirm:
            controls.submit_supplement(s, plan, user, {"content": "决定之后的要求"})
        s.commit()
    with factory() as s:
        plan = s.get(Plan, planned)
        rows = list(s.scalars(select(Supplement).where(Supplement.plan_id == planned)))
        assert {r.content for r in rows if r.status == "applied" and r.applied_plan_version == plan.plan_version} == set(requests)
        assert [r.content for r in rows if r.status == "received"] == (["决定之后的要求"] if confirm else [])
