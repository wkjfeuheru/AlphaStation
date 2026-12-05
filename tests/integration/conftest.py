"""Shared database and research fixtures for isolated integration runs."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import text


@pytest.fixture(scope='module')
def factory():
    assert os.environ['POSTGRES_DB'].endswith('_s1_test')
    from alembic import command
    from alembic.config import Config
    from finance_multiagent.db.session import session_factory
    command.upgrade(Config('alembic.ini'), 'head')
    return session_factory()


@pytest.fixture
def planned(factory, monkeypatch):
    from finance_multiagent.core.ids import encode_id
    from finance_multiagent.governance.auth import actor_id
    from finance_multiagent.services import research_admission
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
            s.commit()
        finally:
            actor_id.reset(marker)
    return ident
