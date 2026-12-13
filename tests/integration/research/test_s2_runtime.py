"""Exercise the production Planner/branch seams with deterministic model and source fixtures."""
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.application.research import branches as branch
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import orchestration as planner

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


def test_planner_parallel_pipeline_observes_results_and_resumes(factory, planned, monkeypatch):
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.application.research.execution import REGISTRY

    connector = "s2-fixture-" + uuid4().hex[:8]
    with factory() as s:
        s.execute(text("""INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,
            discovered_tools,enabled_tools,created_by) VALUES (:id,:name,'S2','mcp','streamable_http',
            'http://fixture.invalid/mcp', '[{"name":"last_update_time","description":"fixture","input_schema":{"type":"object"}}]',
            '["last_update_time"]','test')"""), {"id": uuid4(), "name": connector})
        from integration.source_policy_fixture import MARKET_QUERY, authorize_fixture
        authorize_fixture(s, monkeypatch, planned, connector, "last_update_time", tool_contract=MARKET_QUERY)
        owner = root.claim(s, planned)
        s.commit()
    sent = []
    monkeypatch.setattr(REGISTRY, "_upstream",
                        lambda _, name, params: sent.append((name, params)) or {"price": 12})

    def model(**kwargs):
        state = json.loads(kwargs["user_text"])
        version = state["version"]
        if version == 1:
            tool = kwargs["tools"][0]
            tok = tool_call_id.set("write-first-graph")
            try:
                def node(k, args, deps=()):
                    return {"key": k, "kind":"tool", "objective": k, "tool": connector + "::last_update_time",
                            "depends_on": list(deps), "arguments": args}
                response = json.loads(tool.invoke({"base_version":1,"reason":"分支与下游",
                    "add":[node("a", {"ticker":"A"}), node("b", {"ticker":"B"}),
                           node("c", {"upstream":{"from":"a","port":"result"}}, ("a","b"))]}))
                assert response["status"] == "applied"
            finally:
                tool_call_id.reset(tok)
        action = "finish" if version == 2 and all(t["status"] == "SUCCEEDED" for t in state["observations"]["tasks"]) else "wait"
        return json.dumps({"action":action,"summary":"已根据三个步骤的证据完成汇总","unmet":[]}), {}, None

    planner.planner_phase(owner, model_runner=model)
    with factory() as s:
        plan = s.get(Plan, planned)
        assert plan.execution_status == "WAITING" and plan.active_since is not None
        independent = branch.claim(s, planned, capacity=4)
        assert {item["task_key"] for item in independent} == {"a", "b"}
        s.commit()
    for item in independent:
        branch.dispatch(item)
    with factory() as s:
        plan = root.locked(s, planned)
        dependent, = branch.claim(s, planned, capacity=4)
        assert dependent["task_key"] == "c"
        s.commit()
    branch.dispatch(dependent)
    with factory() as s:
        planner.advance(s, root.locked(s, planned))
        again = root.claim(s, planned)
        s.commit()
        assert again["run_id"] == owner["run_id"] and again["lease_token"] != owner["lease_token"]
    planner.planner_phase(again, model_runner=model)
    with factory() as s:
        assert s.get(Plan, planned).execution_status == "SUCCEEDED"
        tasks = list(s.scalars(select(Task).where(Task.plan_id == planned)))
        assert all(t.status == "SUCCEEDED" for t in tasks)
        assert all(s.get(TaskRun, t.current_task_run_id).output_ports["result"]["provenance_id"] for t in tasks)
        assert len(sent) == 3 and sent[-1][1]["upstream"]["provenance_id"]


def test_hybrid_stage_contract_uses_summary_and_preserves_global_mode(factory, planned):
    from finance_multiagent.application.research import planning as graph
    with factory() as s:
        p = root.locked(s, planned)
        p.execution_mode = "hybrid"
        from finance_multiagent.application.compat.profiles import from_legacy
        p.root_spec = {**p.root_spec, "harness_profile": from_legacy("hybrid").to_dict()}
        owner = root.claim(s, planned)
        s.commit()
        graph.write_todos(s, owner, {"request_id":"hybrid", "base_version":1, "reason":"规则明确的批量阶段",
            "add":[{"key":"batch","kind":"ptc","objective":"汇总给定输入","arguments":{"values":[1,2,3]}}]})
        s.commit()
        item, = branch.claim(s, planned, capacity=1, validate=lambda *_: "isolated-adapter")
        s.commit()
    branch.dispatch(item, ptc=lambda args: {"summary": str(sum(args["values"])), "artifact_refs":[]})
    with factory() as s:
        p = s.get(Plan, planned)
        assert p.execution_mode == "hybrid"
        assert planner.observations(s, p)["tasks"][0]["result"]["result"]["summary"] == "6"
        assert p.execution_status == "RUNNING"


def test_unavailable_stage_is_persisted_as_waiting(factory, planned):
    from finance_multiagent.application.research import planning as graph
    with factory() as s:
        p = root.locked(s, planned)
        p.execution_mode = 'hybrid'
        from finance_multiagent.application.compat.profiles import from_legacy
        p.root_spec = {**p.root_spec, "harness_profile": from_legacy('hybrid').to_dict()}
        owner = root.claim(s, planned)
        graph.write_todos(s, owner, {'request_id':'unavailable', 'base_version':1, 'reason':'批量阶段',
            'add':[{'key':'batch','kind':'ptc','objective':'汇总'}]})
        assert branch.claim(s, planned, capacity=1) == []
        s.commit()
        assert planner.observations(s, p)['tasks'][0]['reason'] == 'capability_unavailable'


def test_direct_to_planning_preserves_budget_identity_and_prior_results(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
    from finance_multiagent.application.research import budget as budget
    from finance_multiagent.application.research.routing import Features

    with factory() as s:
        plan = root.locked(s, planned)
        plan.execution_mode = 'direct'
        from finance_multiagent.application.compat.profiles import from_legacy
        plan.root_spec = {**plan.root_spec, "harness_profile": from_legacy('direct').to_dict()}
        before = plan.route_decision_id
        owner = root.claim(s, planned)
        run = s.get(PlanRun, owner['run_id'])
        run.output_ports = {'summary':'already collected'}
        budget.hold(s, planned, 'tool_calls', 'original-call', 1)
        budget.settle(s, planned, 'tool_calls', 'original-call', 1)
        decision = planner.reroute(s, owner, Features(intent='research', scope={}, completion='同一目标',
            dynamic=True, programmatic=False, missing=[], reason='证据需补充验证'))
        s.commit()
        assert decision.selected_mode == 'planning' and plan.plan_version == 2
        assert s.get(RouteDecision, plan.route_decision_id).previous_id == before
        assert s.get(BudgetAccount, (planned, 'tool_calls')).spent == 1
        assert planner.observations(s, plan)['earlier_outputs'][0]['outputs']['summary'] == 'already collected'

