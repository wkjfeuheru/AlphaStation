"""Published methods, dispatch grants and SQL role retirement against real storage."""
import json
import os

import pytest

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


@pytest.mark.parametrize(("role", "skill", "reference", "other"), [
    ("industry_analyst", "macro_research", "transmission_chain", "company_research"),
    ("financial_analyst", "company_research", "business_model", "macro_research"),
])
def test_dispatch_loads_only_assigned_method_and_rechecks_revocation(factory, planned, role, skill, reference, other):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.research import planning as dynamic_plan
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.application.research import agent_tools as subagent_tools

    with factory() as session:
        skills.publish(session)
        owner = root_execution.claim(session, planned)
        dynamic_plan.write_todos(session, owner, {"request_id": "research", "base_version": 1,
            "reason": "研究方法归属验收", "add": [{"key": "research", "kind": "agent",
            "role_id": role, "objective": "核验研究方法加载"}]})
        subagents.dispatch(session, owner, {"task_key": "research", "role_id": role, "base_version": 2,
            "task_grant": {"tools": [], "skills": [skill]}}, request_id="research")
        work, = branch_runtime.claim(session, planned, capacity=1)
        session.commit()

    callbacks = {tool.name: tool for tool in subagent_tools.instance_tools(work, registry=None)}
    def call(action, **arguments):
        return json.loads(callbacks[action].invoke(arguments))
    card, = call("skill_search")
    assert card["name"] == skill
    loaded = call("skill_load", name=skill, fingerprint=card["fingerprint"], reference=reference)
    assert loaded["content"] == skills.pack_files(skill)[0][f"references/{reference}.md"].decode("utf-8")
    assert call("skill_load", name=other)["error"] == "permission_denied"
    assert call("skill_load", name=skill, fingerprint="sha256:wrong")["error"] == "capability_unavailable"
    assert call("tool_search") == []

    if os.getenv("FMA_ROLE_SKILL_LIVE") == "1":
        live_method_load(factory, planned, work, role, skill, reference)

    with factory() as session:
        plan = session.get(Plan, planned)
        plan.root_spec = {**plan.root_spec, "tool_grant": {**plan.root_spec["tool_grant"], "deny": [skill]}}
        session.commit()
    assert call("skill_search") == []
    assert call("skill_load", name=skill)["error"] == "permission_denied"


def live_method_load(factory, plan_id, work, role, skill, reference):
    """Opt-in real model check; never enabled by the ordinary offline suite."""
    from datetime import timedelta
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.application.runtime import main_profile
    from finance_multiagent.agents.profiles import child_profile
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.shared.clock import now
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    from finance_multiagent.application.research import roles as subagent_roles
    from finance_multiagent.application.research import agent_tools as subagent_tools
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    native = NativeChatModel(model=os.environ["MODEL_STANDARD"], api_key=os.environ["MODEL_KEY"],
                             base_url=os.environ["MODEL_URL"], timeout=20)

    class BoundedProvider:
        calls = 0
        requested = []
        def request_size(self, request):
            return native.request_size(request)
        async def complete(self, request, context):
            self.calls += 1
            assert self.calls <= 5, "live method acceptance exceeded its request cap"
            result = await native.complete(request.override(max_output_tokens=768), context)
            self.requested.extend(result.tool_calls)
            return result

    backend = BoundedProvider()
    with factory() as session:
        workspace = session.get(Plan, plan_id).workspace_id
        # This focused engine probe does not start the worker's heartbeat thread.
        # Cover the bounded provider requests with a test-only execution lease.
        session.get(TaskRun, work["run_id"]).lease_expires_at = now() + timedelta(minutes=3)
        session.commit()
    marker = TASK_OWNER.set(work)
    try:
        answer, usage, _ = run_agent(mode="task", tools=subagent_tools.instance_tools(work, registry=None),
            checkpoint_thread=f"live-method:{plan_id}",
            user_text=f"先搜索并加载 {skill} 方法正文，再按正文指引加载 {reference} 参考资料。"
                      "必须实际调用工具读取两份内容，然后简述该方法的职责边界。无需查询金融数据或计算。",
            prompt=subagent_roles.active(role).instructions,
            on_token=lambda *_: None, should_stop=lambda: False, model=backend,
            saver=SqlCheckpointStore(factory.kw["bind"]),
            budget=ModelBudget(workspace, role, plan_id=plan_id, task_run_id=work["run_id"]),
            profile=child_profile(main_profile(), role=role, tools=[]))
    finally:
        TASK_OWNER.reset(marker)
    loads = [call.arguments for call in backend.requested if call.name == "skill_load"]
    assert any(item.get("name") == skill and item.get("reference") is None for item in loads)
    assert any(item.get("name") == skill and item.get("reference") == reference for item in loads)
    assert answer and usage
    from sqlalchemy import select
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.infrastructure.persistence.checkpoints import checkpoints
    with factory() as session:
        state = session.scalar(select(checkpoints.c.state).where(
            checkpoints.c.namespace == f"live-method:{plan_id}"))
    results = [json.loads(message["content"]) for message in state["messages"] if message["role"] == "tool"]
    bodies = {result.get("content") for result in results if isinstance(result, dict) and result.get("name") == skill}
    files = skills.pack_files(skill)[0]
    for path in ["SKILL.md", f"references/{reference}.md"]:
        assert files[path].decode("utf-8")[:16000] in bodies


def test_workflow_role_rows_persist_and_sql_rejects_retired_profile(factory, planned):
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.research import plans
    with factory() as session:
        skills.publish(session)
        plan = session.get(Plan, planned)
        for role, skill in [("industry_analyst", "macro_research"), ("financial_analyst", "company_research")]:
            task = plans.entry_task(session, plan, {"task_key": skill, "kind": "agent", "profile": role,
                                    "skill": skill, "outputs_spec": {"memo": "json"}})
            session.add(task)
            session.flush()
            assert task.skill_binding["name"] == skill
            with pytest.raises(IntegrityError):
                with session.begin_nested():
                    session.execute(text("UPDATE tasks SET profile='domain-research' WHERE id=:id"), {"id": task.id})
        session.rollback()
