import os
from uuid import UUID
import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_S5_TEST") != "1", reason="isolated stack required"
)


@pytest.mark.parametrize("review", [None, "edit", "reject"])
def test_replay_and_observe(factory, planned, tmp_path, monkeypatch, review):
    import asyncio
    from types import SimpleNamespace
    from benchmarks.memory.runtime import replay_write, observe_recall, replay_decisions
    from finance_multiagent.application.research import memory
    from finance_multiagent.infrastructure.persistence.models.models import (
        Plan,
        Workspace,
    )
    from finance_multiagent.harness.capabilities.memory.middleware import (
        MemoryMiddleware,
    )
    from finance_multiagent.harness.capabilities.context.service import allocate
    from finance_multiagent.harness.core.contracts import ModelRequest

    monkeypatch.setenv("FMA_SESSION_LOG_ENABLED", "1")
    monkeypatch.setenv("FMA_MEMORY_GENERATION", "1")
    with factory() as s:
        ws = s.get(Plan, planned).workspace_id
        owner = s.get(Workspace, ws).owner_id
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY", "1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES", str(ws))

    class FixtureEmbedding:
        collection = "fma_memory_eval_" + ws.hex
        dimensions = 4

        def embed(self, text):
            return [1.0, 0.0, 0.0, 0.0]

    monkeypatch.setattr(memory.embedding, "provider", lambda: FixtureEmbedding())
    events = [
        dict(
            event_id="e1",
            actor_id=str(owner),
            type="plan.created",
            payload={"question": "请记住，默认用中文"},
        ),
        dict(
            event_id="e2",
            actor_id=str(owner),
            type="plan.failed",
            payload={"failure": "报告期不一致，停止比较"},
        ),
    ]

    def extract(job, schema, prompt, values):
        common = dict(
            conditions="",
            source_event_ids=[values["events"][-1]["event_id"]],
            confidence=0.98,
        )
        if job.kind == "intent":
            return dict(
                detected=True,
                confidence=0.72 if review else 0.95,
                explicit=True,
                ambiguous=False,
                denied=False,
                reason="用户明确指定",
                candidates=[
                    dict(
                        **common,
                        kind="preference",
                        key="response.language",
                        text="中文",
                        evidence_status="user_provided",
                    )
                ],
            )
        return dict(
            reason="有可复用经验",
            candidates=[
                dict(
                    **common,
                    kind="experience",
                    text="报告期一致才比较",
                    situation="比较",
                    action="核对报告期",
                    outcome="停止错误比较",
                    evidence_status="observed",
                )
            ],
        )

    result = replay_write(factory, planned, events, tmp_path, extract)
    assert [j["status"] for j in result["jobs"]] == ["completed", "completed"], result
    if review:
        (pref,) = [c for c in result["candidates"] if c["kind"] == "preference"]
        assert pref["status"] == "pending"
        item = dict(id=pref["id"], version=pref["version"], decision=review)
        if review == "edit":
            item.update(content="简体中文", fields={"conditions": "年度报告"})
        from uuid import uuid4

        with pytest.raises(ValueError, match="outside"):
            replay_decisions(factory, planned, uuid4(), [item], tmp_path)
        first, second = replay_decisions(
            factory, planned, owner, [item, item], tmp_path
        )
        assert first == second
        assert first["candidate"]["status"] == (
            "published" if review == "edit" else "rejected"
        )
        if review == "edit":
            assert first["candidate"]["content"]["text"] == "简体中文"
        return
    assert sorted(c["score"] for c in result["candidates"]) == [0.95, 0.98]
    assert {c["status"] for c in result["candidates"]} == {"published"}, result
    with observe_recall(ws) as observer:
        cached = memory.semantic_lookup(ws, owner, "比较报告期")
        recalled = memory.refresh_recalled(ws, owner, cached)

        async def collect():
            middleware = MemoryMiddleware(SimpleNamespace(recall=lambda _: recalled))
            await middleware.before_agent(None, None)

            async def capture(request):
                return request.fragments

            return await middleware.wrap_model_call(
                ModelRequest(messages=[], tools=[]), capture
            )

        fragments = asyncio.run(collect())
        messages = allocate(
            fragments, [], budget=1, cost=lambda m: 1, prepare_history=lambda m, b: m
        )
        observer.sent(ModelRequest(messages=messages, tools=[]))
        assert len(observer.raw[0]) == 1
        assert len(observer.rounds[0]["r2"]) == 2
        assert [i["kind"] for i in observer.rounds[0]["dispatches"][0]["r3"]] == [
            "preference"
        ]
        with factory() as s:
            memory.delete_memory(
                s, owner, UUID(cached[0]["id"]), expected=cached[0]["revision"]
            )
            s.commit()
        assert len(memory.refresh_recalled(ws, owner, cached)) == 1
        assert observer.rounds[-1]["r1_ref"] == 0
        assert len(observer.raw) == 1
    snap = observer.snapshot()
    assert len(snap["r1"]) == 1 and len(snap["r2"]) == 2 and len(snap["r3"]) == 1


@pytest.mark.parametrize("arm", ["A", "B"])
def test_agent_memory_switch_uses_real_model_request(factory, monkeypatch, arm):
    from uuid import uuid4
    from benchmarks.memory.runtime import run_agent
    from benchmarks.harness.runtime import create_owner
    from finance_multiagent.agents.profiles import main_profile
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.application.research import memory, root_state
    from finance_multiagent.infrastructure.persistence.models.models import Workspace

    monkeypatch.setenv("FMA_SESSION_LOG_ENABLED", "1")
    monkeypatch.setenv("FMA_MEMORY_GENERATION", "1")
    monkeypatch.setenv(
        "FMA_RESEARCH_BUDGET_CONFIG",
        '{"tokens":{"limit":120000},"tool_calls":{"limit":100},"execution_ms":{"limit":600000},"recoveries":{"limit":3},"cost_cny":{"limit":0}}',
    )
    owner, ws, plan = create_owner(
        factory, {"instruction": "分析年度业绩"}, main_profile()
    )
    with factory() as s:
        actor = s.get(Workspace, ws).owner_id
        memory.write_preference(
            s,
            ws,
            actor,
            "research.unit",
            {"text": "万亿元", "conditions": ""},
            uuid4(),
            expected=0,
        )
        s.commit()

    class Offline:
        def request_size(self, request):
            return 5000

        async def complete(self, request, context):
            assert ("万亿元" in str(request.messages)) == (arm == "B")
            return ModelResponse(
                content="已完成", usage={"input_tokens": 99, "output_tokens": 5}
            )

    result, obs = run_agent(
        factory,
        owner=owner,
        workspace=ws,
        session=str(plan),
        question="分析年度业绩",
        mode="direct",
        arm=arm,
        tools=[],
        model=Offline(),
        budget=ModelBudget(ws, "leader", plan_id=plan),
        should_stop=lambda: False,
    )
    assert result[0] == "已完成"
    if arm == "B":
        assert obs.snapshot()["r3"][0]["kind"] == "preference"
    else:
        assert not obs.rounds
    with factory() as s:
        root_state.finish(s, owner, {"summary": "offline"}, checkpoint=result[2])
        s.commit()
