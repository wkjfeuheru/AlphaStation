import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest


pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


def seed(factory, planned):
    from finance_multiagent.application.research import planning as graph
    from finance_multiagent.application.research import root_state as root
    with factory() as s:
        owner = root.claim(s, planned)
        graph.write_todos(s, owner, {"request_id":"draft","base_version":1,"reason":"两家公司",
            "add":[{"key":name, "kind":"agent", "role_id":"financial_analyst",
                    "objective":f"财务分析 {name}", "arguments":{"company":name}}
                   for name in ("alpha","beta")]})
        s.commit()
        return owner


def test_dispatch_registration_and_parallel_instance_isolation(factory, planned, monkeypatch):
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.research import subagent_worker as subagent_runtime
    owner = seed(factory, planned)
    with factory() as s:
        assert branch.claim(s, planned, capacity=2) == []
        for name in ("alpha","beta"):
            payload = {"task_key":name,"role_id":"financial_analyst","base_version":2,
                       "task_grant":{"tools":[],"skills":[]}}
            accepted = subagents.dispatch(s, owner, payload, request_id=name)
            assert accepted["run_id"] is None
            assert subagents.dispatch(s, owner, payload, request_id=name)["instance_id"] == accepted["instance_id"]
        s.commit()
        work = branch.claim(s, planned, capacity=2)
        assert len(work) == 2
        s.commit()

    observed = {}
    started = Barrier(3, timeout=10)
    finish = Event()

    def model(**kwargs):
        from finance_multiagent.application.research.roles import active
        assert kwargs["prompt"].startswith(active("financial_analyst").instructions)
        frozen = json.loads(kwargs["user_text"])["inputs"]
        observed[frozen["company"]] = kwargs["checkpoint_thread"]
        assert not any(t.name == "agent_dispatch" for t in kwargs["tools"])
        started.wait()
        assert finish.wait(10)
        return json.dumps({"summary": frozen["company"] + " 已分析"}), {}, None

    monkeypatch.setattr(subagent_runtime, "run_agent", model)
    from finance_multiagent.application.research import planning as dynamic_plan
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(branch.dispatch, item) for item in work]
        try:
            started.wait()
            with factory() as s:
                by_key = {item["task_key"]: item for item in work}
                assert {item["status"] for item in subagents.instances(s, planned)} == {"RUNNING"}
                dynamic_plan.cancel_branch(s, planned, by_key["alpha"]["task_id"], reason="取消一项")
                s.commit()
        finally:
            finish.set()
        for future in futures:
            future.result(timeout=10)
    with factory() as s:
        entries = subagents.instances(s, planned)
        by_key = {item["task_key"]: item for item in entries}
        assert by_key["alpha"]["status"] == "CANCELLED" and by_key["alpha"]["result"] is None
        assert by_key["beta"]["status"] == "SUCCEEDED" and by_key["beta"]["result"]["summary"] == "beta 已分析"
        assert len(set(observed.values())) == 2


def test_dispatch_rejects_nested_unknown_role_and_instruction_override(factory, planned):
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    owner = seed(factory, planned)
    data = {"task_key":"alpha","role_id":"financial_analyst","base_version":2}
    with factory() as s:
        for patch in ({"role_id":"missing"}, {"instructions":"pretend to be leader"},
                      {"task_grant":{"tools":["review.check"]}}):
            with pytest.raises(DomainError):
                subagents.dispatch(s, owner, {**data,**patch}, request_id="bad")
        token = TASK_OWNER.set({"run_id":owner["run_id"]})
        try:
            with pytest.raises(DomainError, match="主 Agent"):
                subagents.dispatch(s, owner, data, request_id="nested")
        finally:
            TASK_OWNER.reset(token)


def test_wait_restores_same_task_in_a_new_instance(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.research import subagent_worker as subagent_runtime
    from finance_multiagent.shared.clock import now

    owner = seed(factory, planned)
    payload = {"role_id":"financial_analyst","base_version":2,"task_grant":{"tools":[],"skills":[]}}
    with factory() as s:
        first = subagents.dispatch(s, owner, {**payload,"task_key":"alpha"}, request_id="alpha")
        target = {"task_ids":[first["task_id"]]}
        assert subagents.wait(s, owner, target)["status"] == "waiting"
        subagents.dispatch(s, owner, {**payload,"task_key":"beta"}, request_id="beta")
        assert subagents.wait(s, owner, target)["status"] == "background"
        work = branch.claim(s, planned, capacity=2)
        initial = next(item for item in work if item["task_key"] == "alpha")
        s.get(TaskRun, initial["run_id"]).lease_expires_at = now() - timedelta(seconds=1)
        s.commit()
    with factory() as s:
        branch.recover(s, s.get(Plan, planned, with_for_update=True))
        work = branch.claim(s, planned, capacity=2)
        assert len(work) == 1 and work[0]["task_id"] == initial["task_id"]
        assert work[0]["run_id"] != initial["run_id"]
        s.commit()

    def model(**kwargs):
        assert kwargs["resume_checkpoint"]
        assert kwargs["checkpoint_thread"] == f"subagent:{initial['task_id']}:v1"
        return '{"summary":"恢复后完成"}', {}, None

    monkeypatch.setattr(subagent_runtime, "run_agent", model)
    branch.dispatch(work[0])
    with factory() as s:
        assert subagents.wait(s, owner, target)["status"] == "ready"
        entries = [r for r in subagents.instances(s, planned) if r["task_id"] == first["task_id"]]
        assert {r["status"] for r in entries} == {"INTERRUPTED","SUCCEEDED"}
        assert len({r["instance_id"] for r in entries}) == 2


def test_main_agent_dispatch_and_resume_through_runtime(factory, planned, monkeypatch):
    from uuid import uuid4

    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.infrastructure.persistence.models.models import CostLedger
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import orchestration as planning
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import subagent_worker as subagent_runtime

    def planner(**kwargs):
        tools = {t.name: t for t in kwargs["tools"]}
        assert any(r["role_id"] == "industry_analyst" for r in json.loads(tools["tool_search"].invoke({})))
        token = tool_call_id.set("planner-dispatch")
        try:
            receipt = json.loads(tools["agent_dispatch"].invoke({"role_id":"industry_analyst","base_version":1,
                "goal":"核查行业格局","task_grant":{"tools":[],"skills":[]}}))
        finally:
            tool_call_id.reset(token)
        waiting = json.loads(tools["agent_wait"].invoke({"task_ids":[receipt["task_id"]]}))
        assert waiting["status"] == "waiting"
        return '{"action":"wait","summary":"","unmet":[]}', {}, None

    call_id = uuid4()
    monkeypatch.setattr(budget, "require_tier", lambda _: {"price_per_mtok":"10", "model_name":"fixture"})
    def child(**kwargs):
        meter = kwargs["budget"]
        meter.reserve(call_id, "standard", 10, 50)
        meter.settle(call_id, 10, 20, 100)
        return '{"summary":"行业比较完成"}', {}, "child-checkpoint"

    with factory() as s:
        owner = root.claim(s, planned)
        s.commit()
    planning.planner_phase(owner, model_runner=planner)
    with factory() as s:
        plan = s.get(Plan, planned)
        assert plan.execution_status == "WAITING"
        assert plan.orchestration["agent_wait"]
        item, = branch.claim(s, planned, capacity=1)
        s.commit()
    monkeypatch.setattr(subagent_runtime, "run_agent", child)
    branch.dispatch(item)
    with factory() as s:
        plan = s.get(Plan, planned, with_for_update=True)
        ledger = s.get(CostLedger, call_id)
        assert ledger.task_run_id == item["run_id"] and ledger.plan_run_id is None
        assert s.get(BudgetAccount, (planned, "tokens")).spent == 30
        planning.advance(s, plan)
        assert plan.execution_status == "PENDING"
        resumed = root.claim(s, planned)
        s.commit()

    def close(**kwargs):
        step, = json.loads(kwargs["user_text"])["observations"]["tasks"]
        assert step["result"]["summary"] == "行业比较完成"
        assert step["result"]["result_ref"].startswith("art_")
        return '{"action":"finish","summary":"主 Agent 已汇总","unmet":[]}', {}, None

    planning.planner_phase(resumed, model_runner=close)
    with factory() as s:
        assert s.get(Plan, planned).execution_status == "SUCCEEDED"


def test_skill_loaded_from_object_store_and_revoked_before_resume(factory, planned):
    from sqlalchemy import select
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.research import agent_tools as subagent_tools
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.shared.clock import now

    owner = seed(factory, planned)
    with factory() as s:
        skills.publish(s)
        subagents.dispatch(s, owner, {"task_key":"alpha","role_id":"financial_analyst","base_version":2,
              "task_grant":{"tools":["write"],"skills":["financial_analysis"]}}, request_id="alpha")
        work, = branch.claim(s, planned, capacity=1)
        s.commit()

    callbacks = {tool.name: tool for tool in subagent_tools.instance_tools(work, registry=None)}
    def call(action, **kwargs):
        return json.loads(callbacks[action].invoke(kwargs))

    assert {x["name"] for x in call("tool_search")} == {"write"}
    assert call("tool_load", name="evidence.read")["error"] == "permission_denied"
    entry, = call("skill_search")
    assert entry["name"] == "financial_analysis"
    loaded = call("skill_load", name=entry["name"], fingerprint=entry["fingerprint"])
    assert loaded["fingerprint"] == entry["fingerprint"]
    assert call("skill_load", name="research_review")["error"] == "permission_denied"
    with factory() as s:
        skill = s.scalar(select(Skill).where(Skill.name == entry["name"]))
        skill.status = "disabled"
        s.commit()
    assert call("skill_search") == []
    assert call("skill_load", name=entry["name"])["error"] == "permission_denied"
    with factory() as s:
        s.get(TaskRun, work["run_id"]).lease_expires_at = now() - timedelta(seconds=1)
        s.commit()
    with factory() as s:
        branch.recover(s, s.get(Plan, planned, with_for_update=True))
        assert branch.claim(s, planned, capacity=1) == []
        entry, = subagents.instances(s, planned)
        assert entry["waiting_reason"] == "capability_unavailable"
        s.rollback()
    with factory() as s:
        s.scalar(select(Skill).where(Skill.name == "financial_analysis")).status = "enabled"
        s.commit()


def test_role_methods_are_readable_from_published_bundles(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.research import roles as subagent_roles
    from finance_multiagent.application.research import agent_tools as subagent_tools

    with factory() as session:
        skills.publish(session)
        plan = session.get(Plan, planned)
        for role in subagent_roles.catalog().values():
            pins = subagent_tools.available_skills(session, plan, role.skills, role.id)
            assert set(pins) == set(role.skills)
            for name, (row, bundle) in pins.items():
                loaded = subagent_tools.skill_text(row, bundle, subagent_tools.LoadSkill(name=name))
                assert loaded["content"] == skills.pack_files(name)[0]["SKILL.md"].decode("utf-8")
                assert role.instructions not in loaded["content"]
        plan.root_spec = {**plan.root_spec, "tool_grant": {"capabilities": ["skill"], "deny": []}}
        assert not subagent_tools.available_skills(session, plan, ["evidence_research"], "data_researcher")


def test_publishing_retires_role_pack_and_preserves_frozen_content(factory, tmp_path, monkeypatch):
    from finance_multiagent.application.research import skill_bundles as skills

    name = "source_check"
    path = tmp_path / name
    path.mkdir()
    content = b"---\nname: source_check\nversion: 1.0.0\n---\n# Historical procedure\n"
    (path / "SKILL.md").write_bytes(content)
    with factory() as session:
        with monkeypatch.context() as previous:
            previous.setattr(skills, "CATALOG", {name: ("source", ["data_researcher"], [], False, "")})
            previous.setattr(skills, "PACK_ROOT", tmp_path)
            previous.setattr(skills, "RETIRED_ROLE_PACKS", frozenset())
            skills.publish(session)
            _, old = skills.resolve(session, name)
            assert old.status == "current"
            fingerprint = old.fingerprint
        skills.publish(session)
        row, archived = skills.resolve(session, name, fingerprint=fingerprint)
        assert row.status == "disabled" and not row.user_selectable
        assert archived.status == "archived"
        assert skills.read_file(archived, "SKILL.md") == content


def test_instance_api_checks_workspace_and_hides_internal_fields(factory, planned):
    import asyncio
    from uuid import UUID, uuid4

    import httpx
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.accounts.auth import hash_password

    owner = seed(factory, planned)
    password = "isolated-S3-fixture-password"
    with factory() as s:
        primary = s.get(User, UUID(s.get(Plan, planned).root_spec["initiator_id"]))
        outsider = User(id=uuid4(), email=f"{uuid4()}@test.invalid", display_name="S3 outsider",
                        password_hash=hash_password(password))
        primary.password_hash = outsider.password_hash
        emails = primary.email, outsider.email
        s.add(outsider)
        row = subagents.dispatch(s, owner, {"task_key":"alpha","role_id":"financial_analyst","base_version":2},
                                 request_id="api")
        s.commit()
    paths = f"/api/v1/plans/{encode_id('pl',planned)}/instances", f"/api/v1/instances/{row['instance_id']}"

    async def exercise():
        for index, email in enumerate(emails):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
                response = await client.post("/api/v1/auth/login", json={"email":email,"password":password})
                assert response.status_code == 200, response.text
                if index:
                    for path in paths:
                        assert (await client.get(path)).status_code in {403,404}
                    continue
                roles = await client.get("/api/v1/agent-roles")
                assert len(roles.json()["items"]) == 7 and "instructions" not in roles.text
                entries = await client.get(paths[0])
                assert entries.json()["items"] == [row]
                detail = await client.get(paths[1])
                assert detail.json()["effective_grant"] is None
                assert detail.json()["role_id"] == "financial_analyst"
                assert not ({"instructions","lease_token","resolved_inputs"} & detail.json().keys())

    asyncio.run(exercise())


def test_gateway_rechecks_tool_grant_and_reviewer_cannot_forge_outcome(factory, planned, monkeypatch):
    from uuid import uuid4

    from sqlalchemy import select, text
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import subagent_worker as subagent_runtime
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.research import execution as task_runtime

    owner = seed(factory, planned)
    fixture = uuid4()
    remote = "iwencai::query_market_data"
    discovered = [{"name":"query_market_data","description":"quote","input_schema":{"type":"object",
        "properties":{"symbol":{"type":"string"}},"required":["symbol"],"additionalProperties":False}}]
    with factory() as s:
        s.execute(text("""INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,
            discovered_tools,enabled_tools,created_by) VALUES
            (:id,'iwencai','S3 quote fixture','mcp','streamable_http','http://fixture.invalid/mcp',
             CAST(:discovered AS jsonb),'["query_market_data"]','test')"""),
             {"id":fixture,"discovered":json.dumps(discovered)})
        from integration.source_policy_fixture import authorize_fixture
        authorize_fixture(s, monkeypatch, planned, "iwencai", "query_market_data")
        subagents.dispatch(s, owner, {"role_id":"data_researcher","base_version":2,"goal":"查询报价",
            "task_grant":{"tools":[remote],"skills":[]}}, request_id="quote")
        work, = branch.claim(s, planned, capacity=1)
        s.commit()

    requests = []
    def upstream(*args):
        requests.append(args)
        return {"price":"12.50","currency":"CNY", "datas":[{"price":"12.50","currency":"CNY"}]}
    monkeypatch.setattr(task_runtime.REGISTRY, "_upstream", upstream)

    def model(**kwargs):
        capabilities = {t.name: t for t in kwargs["tools"]}
        def call(action, payload, identity):
            token = tool_call_id.set(identity)
            try:
                return json.loads(capabilities[action].invoke(payload))
            finally:
                tool_call_id.reset(token)
        params = {"name":remote,"arguments":{"symbol":"S3FIXTURE"}}
        if "查询报价" in kwargs["user_text"]:
            assert call(remote, params["arguments"], "call")["error"] == "permission_denied"
            assert call("tool_load", {"name":remote}, "load")["name"] == remote
            assert call(remote, {}, "invalid")["error"] == "contract_violation"
            value = call(remote, params["arguments"], "call")
            assert value.get("provenance_id"), value
            assert call(remote, params["arguments"], "call") == value
            with factory() as s:
                s.execute(text("UPDATE connectors SET enabled=false WHERE id=:id"), {"id":fixture})
                s.commit()
            assert call(remote, params["arguments"], "revoked")["error"] == "permission_denied"
            return '{"summary":"撤权后的旧摘要"}', {}, None
        ref, = json.loads(kwargs["user_text"])["material_refs"]
        assert call("tool_load", {"name":"review.check"}, "review-load")["name"] == "review.check"
        check = call("review.check", {"kind":"numeric","ref":ref,"path":["price"],"expected":"99"}, "review-check")
        assert check["outcome"] == "mismatch", check
        return '{"summary":"模型声称通过"}', {}, None

    monkeypatch.setattr(subagent_runtime, "run_agent", model)
    try:
        branch.dispatch(work)
        with factory() as s:
            row, = subagents.instances(s, planned)
            assert row["status"] == "WAITING" and row["result"] is None
            call = s.scalar(select(ToolInvocation).where(ToolInvocation.task_run_id == work["run_id"]))
            evidence = s.scalar(select(ProvenanceRecord).where(ProvenanceRecord.invocation_id == call.id))
            assert evidence.task_run_id == work["run_id"] and evidence.agent == "data_researcher"
            assert len(requests) == 1
            subagents.dispatch(s, owner, {"role_id":"reviewer","base_version":3,"goal":"复核报价",
                "input_refs":call.provenance_ids,"task_grant":{"tools":["review.check"],"skills":[]}},
                request_id="review")
            review, = branch.claim(s, planned, capacity=1)
            s.commit()
        branch.dispatch(review)
        with factory() as s:
            result = next(row["result"] for row in subagents.instances(s, planned) if row["role_id"] == "reviewer")
            assert result["summary"] == "模型声称通过"
            assert result["checks"][0]["outcome"] == "mismatch"
    finally:
        with factory() as s:
            s.execute(text("DELETE FROM connectors WHERE id=:id"), {"id":fixture})
            s.commit()



def test_subagent_can_read_its_own_versioned_file_references(factory, planned):
    from uuid import uuid4
    from finance_multiagent.application.research import branches as branch
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.research import agent_tools as subagent_tools
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    owner = seed(factory, planned)
    with factory() as session:
        subagents.dispatch(session, owner, {"task_key": "alpha", "role_id": "financial_analyst", "base_version": 2,
            "task_grant": {"tools": ["read", "write"], "skills": []}}, request_id="own-file")
        work, = branch.claim(session, planned, capacity=1)
        session.commit()
    tools = {tool.name: tool for tool in subagent_tools.instance_tools(work, registry=None)}
    def call(name, **args):
        marker = tool_call_id.set(uuid4().hex)
        try:
            return json.loads(tools[name].invoke(args))
        finally:
            tool_call_id.reset(marker)
    first = call("write", path="analysis.txt", content="original")
    assert first.get("artifact_refs"), first
    assert call("read", ref=first["file_ids"][0]).get("text") == "original"
    second = call("write", path="analysis.txt", content="updated", expected_sha256=first["sha256"])
    assert second["artifact_refs"][0]["version"] > first["artifact_refs"][0]["version"]
    assert call("read", ref=first["file_ids"][0]).get("text") == "original"
    assert call("read", path="analysis.txt")["text"] == "updated"
