"""Settings use the existing permission, budget and audit contracts."""
import os
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from finance_multiagent.shared.clock import now
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.persistence.models.models import AuditLog
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.application.accounts.auth import hash_password
from finance_multiagent.composition.web import app

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated PostgreSQL and Redis required")


def test_consolidated_settings_keep_cost_budget_and_audit_contracts(factory, monkeypatch):
    monkeypatch.setenv("FMA_AUTH_MODE", "account")
    monkeypatch.setenv("FMA_COOKIE_SECURE", "false")
    member_id, admin_id = uuid4(), uuid4()
    member_email, admin_email = f"{member_id}@test.invalid", f"{admin_id}@test.invalid"
    password = "isolated-settings-password"
    first, second = uuid4(), uuid4()
    stamp = now() - timedelta(minutes=1)
    action = "settings_test." + uuid4().hex
    audit_ids = sorted([uuid4(), uuid4()], reverse=True)
    with factory.begin() as db:
        encoded = hash_password(password)
        db.add_all([
            User(id=member_id, email=member_email, display_name="Settings member", password_hash=encoded, role="member"),
            User(id=admin_id, email=admin_email, display_name="Settings admin", password_hash=encoded, role="admin"),
        ])
        db.flush()
        for workspace, owner in [(first, member_id), (second, admin_id)]:
            db.add(Workspace(id=workspace, owner_id=owner, name=str(workspace),
                             last_activity_at=stamp, created_at=stamp, updated_at=stamp))
        db.flush()
        for workspace, tier, cost in [(first, "fast", "1.20"), (first, "strong", "2.30"), (second, "standard", "99")]:
            db.add(CostLedger(id=uuid4(), workspace_id=workspace, agent="leader", model_tier=tier,
                              prompt_tokens=17, completion_tokens=3, cost_cny=Decimal(cost), created_at=stamp))
        for ident in audit_ids:
            db.add(AuditLog(id=ident, actor_id=encode_id("us", member_id), actor_role="member",
                            workspace_id=first, action=action, target_type="workspace", target_id=first,
                            created_at=stamp, detail={"test": True}))

    def login(client, email):
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]

    with TestClient(app) as member:
        login(member, member_email)
        own_route = "/api/v1/workspaces/" + encode_id("ws", first)
        cost = member.get("/api/v1/cost", params={"limit": 1})
        assert cost.status_code == 200, cost.text
        cost = cost.json()
        page = member.get("/api/v1/cost", params={"limit": 1, "cursor": cost["next_cursor"]}).json()
        assert [row["key"] for row in cost["groups"] + page["groups"]] == ["fast", "strong"]
        assert cost["total"] == page["total"] == {
            "cost_cny": "3.500000", "prompt_tokens": 34, "completion_tokens": 6, "model_calls": 2,
        }
        assert member.get("/api/v1/cost", params={"workspace_id": encode_id("ws", second)}).status_code == 404
        assert member.get("/api/v1/audit-logs").status_code == 403

        headers = {"If-Match": str(member.get(own_route).json()["version"])}
        changed = member.patch(own_route, headers=headers, json={"turn_warn_cny": "0.4", "turn_limit_cny": "1.4"})
        assert changed.status_code == 200, changed.text
        saved = member.get(own_route).json()
        assert Decimal(saved["turn_warn_cny"]) == Decimal("0.4") and Decimal(saved["turn_limit_cny"]) == Decimal("1.4")
        assert member.patch(own_route, headers=headers, json={"turn_warn_cny": "0.2"}).status_code == 409

    with TestClient(app) as admin:
        login(admin, admin_email)
        params = {"action": action, "actor": encode_id("us", member_id), "target_type": "workspace",
                  "target_id": encode_id("ws", first), "limit": 1,
                  "from": (stamp - timedelta(seconds=1)).isoformat(), "to": (stamp + timedelta(seconds=1)).isoformat()}
        recent = admin.get("/api/v1/audit-logs", params=params)
        assert recent.status_code == 200, recent.text
        older = admin.get("/api/v1/audit-logs", params={**params, "cursor": recent.json()["next_cursor"]})
        assert older.status_code == 200, older.text
        rows = recent.json()["items"] + older.json()["items"]
        assert [row["id"] for row in rows] == list(map(str, audit_ids))
        assert all(row["actor_id"] == encode_id("us", member_id) and row["detail"] == {"test": True} for row in rows)
        assert older.json()["next_cursor"] is None
