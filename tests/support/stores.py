"""Shared database and research fixtures for isolated integration runs."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import text


@pytest.fixture(autouse=True)
def offline_requirement_extractor(monkeypatch):
    """Unrelated integration scenarios use a no-extra-conditions model fixture.

    Contract tests replace this with their own proposals. Never call paid models
    while exercising database, queue, authorization or recovery behavior.
    """
    from finance_multiagent.application.research.contracts import extraction
    monkeypatch.setattr(extraction, "extract_with_model", lambda sources, current, **kwargs: {
        "narrative_summary": "隔离测试场景", "operations": [], "ambiguities": [],
    })


@pytest.fixture(scope='module')
def factory():
    assert os.environ['POSTGRES_DB'].endswith('_s1_test')
    from alembic import command
    from alembic.config import Config
    from finance_multiagent.infrastructure.persistence.session import session_factory
    command.upgrade(Config('alembic.ini'), 'head')
    return session_factory()


@pytest.fixture
def planned(factory, monkeypatch):
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.research import admission as research_admission
    monkeypatch.setenv("FMA_RESEARCH_BUDGET_CONFIG", '{"tokens":{"limit":100000},"tool_calls":{"limit":100},"execution_ms":{"limit":600000},"recoveries":{"limit":10}}')
    user, workspace = uuid4(), uuid4()
    with factory() as s:
        s.execute(text("INSERT INTO users(id,email,display_name,password_hash) VALUES (:u,:email,'S2','unused')"),
                  {"u": user, "email": f"{user}@test.invalid"})
        s.execute(text("INSERT INTO workspaces(id,name,owner_id) VALUES (:w,:name,:u)"),
                  {"w": workspace, "u": user, "name": f"S2 {workspace}"})
        marker = actor_id.set(user)
        try:
            plan = research_admission.admit(s, {"workspace_id": encode_id("ws", workspace), "objective": "研究竞争格局"},
                                            classify=lambda _: {"intent":"research","scope":{},"completion":"研究结论",
                                                "dynamic":True,"programmatic":False,"missing":[],"reason":"需要观察"})
            ident = plan.id
            # This fixture's objective has no precise requirements. Direct planner
            # tests begin after admission and intentionally bypass root dispatch.
            from finance_multiagent.application.research.contracts.model import empty_contract
            plan.orchestration = {**plan.orchestration, "research_contract": {
                **empty_contract(), "initialized": True, "status": "ready", "processed_sources": ["request"]}}
            s.commit()
        finally:
            actor_id.reset(marker)
    return ident
