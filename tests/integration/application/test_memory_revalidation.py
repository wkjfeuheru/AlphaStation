"""Recall must use current SQL heads without an N-query version check."""
import os
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, update, text

pytestmark = pytest.mark.skipif(os.getenv("FMA_S5_TEST") != "1", reason="isolated database required")


def test_recall_batches_heads_preserves_order_and_observes_committed_deletion(factory, planned, monkeypatch):
    from finance_multiagent.shared.clock import now
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.application.research import memory as memory
    with factory() as session:
        plan = session.get(Plan, planned)
        workspace, actor = plan.workspace_id, UUID(plan.root_spec["initiator_id"])
        keys = [uuid4() for _ in range(8)]
        other_workspace, foreign_key = uuid4(), uuid4()
        session.execute(text("INSERT INTO workspaces(id,name,owner_id) VALUES (:id,:name,:actor)"),
                        {"id": other_workspace, "name": f"other memory scope {other_workspace}", "actor": actor})
        session.add(MemoryHead(logical_id=foreign_key, workspace_id=other_workspace, revision=1,
                    point_id=uuid4(), collection="batch-test", updated_at=now()))
        session.add_all([MemoryHead(logical_id=key, workspace_id=workspace, revision=1,
                        point_id=uuid4(), collection="batch-test", updated_at=now()) for key in keys])
        session.commit()
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY", "1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES", str(workspace))
    cached = [{"id": str(key), "revision": 1, "text": str(i), "kind": "method"}
              for i, key in enumerate(reversed(keys))]
    queries = []
    def record(connection, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT") and "memory_publications" in statement:
            queries.append(statement)
    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert memory.refresh_recalled(workspace, actor, cached) == cached
        assert len(queries) == 1
        # A separate transaction commits after recall was cached, before revalidation.
        with factory() as writer:
            writer.execute(update(MemoryHead).where(MemoryHead.logical_id == keys[0]).values(deleted_at=now()))
            writer.execute(update(MemoryHead).where(MemoryHead.logical_id == keys[1]).values(revision=2))
            writer.commit()
        queries.clear()
        stale = [*cached, {"id": "bad-id", "revision": 1}, {"id": str(foreign_key), "revision": 1},
                 {**cached[0], "valid_until": "not-a-time"},
                 {**cached[0], "valid_until": (now()-timedelta(seconds=1)).isoformat()},
                 {**cached[0], "valid_until": "2000-01-01T00:00:00"}]
        assert memory.refresh_recalled(workspace, actor, stale) == cached[:-2]
        assert len(queries) == 1
        queries.clear()
        assert memory.refresh_recalled(workspace, actor, []) == []
        assert queries == []
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_research_budget_discards_recall_but_keeps_exact_constraints(factory, planned, monkeypatch):
    import asyncio
    import json
    from finance_multiagent.application.research.context import middleware
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.harness.capabilities.context.middleware import ContextFragment
    from finance_multiagent.harness.core.contracts import ModelRequest
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    monkeypatch.setenv("FMA_S5_CONTEXT_LIMIT", "12000")
    with factory() as session:
        plan = session.get(Plan, planned)
        plan.orchestration = {**plan.orchestration, "constraints": {**plan.orchestration.get("constraints", {}),
                              "currency": "CNY", "report_period": "2025Q4"}}
        owner = root_execution.claim(session, planned)
        session.commit()
    current = [{"role": "user", "content": "只核对 2025Q4 的人民币收入"}]
    request = ModelRequest(messages=current, tools=[], fragments=(
        ContextFragment("recall", "memory", "无关背景"*10000, required=False),))
    async def model(value):
        return value
    marker = ROOT_OWNER.set(owner)
    try:
        result = asyncio.run(middleware().wrap_model_call(request, model))
    finally:
        ROOT_OWNER.reset(marker)
    assert result.messages[-1] == current[0]
    content = json.dumps(result.messages, ensure_ascii=False)
    assert '"currency": "CNY"' in result.messages[0]["content"]
    assert '"report_period": "2025Q4"' in result.messages[0]["content"]
    assert "无关背景" not in content and result.fragments == ()
