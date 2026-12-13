from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.operations import model_budget as budget
from finance_multiagent.harness.capabilities.budget.policy import assess_budget
from finance_multiagent.harness.capabilities.budget.policy import ledger_cost


def test_workspace_warning_and_hard_stop_use_configured_cny_limits():
    assert assess_budget(used="4.000000", incoming="0.500000", warn="5.000000", limit="20.000000") == "ok"
    assert assess_budget(used="4.800000", incoming="0.300000", warn="5.000000", limit="20.000000") == "warn"
    stopped = assess_budget(used="19.500000", incoming="0.600000", warn="5.000000", limit="20.000000")
    assert stopped == "stop"


def test_cost_uses_the_selected_tier_price_and_token_counts():
    row = ledger_cost(tier="standard", model_name="gpt-test", prompt_tokens=1000, completion_tokens=500,
                      price_per_mtok="12.0000", duration_ms=800)
    assert row["model_tier"] == "standard"
    assert row["model_name"] == "gpt-test"
    assert row["prompt_tokens"] == 1000
    assert row["completion_tokens"] == 500
    assert row["duration_ms"] == 800
    assert row["cost_cny"] == "0.018000"


def test_reservation_ttl_reads_env(monkeypatch):
    monkeypatch.delenv("FMA_BUDGET_RESERVATION_TTL_HOURS", raising=False)
    assert budget.reservation_ttl_hours() == 24
    monkeypatch.setenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "0")
    assert budget.reservation_ttl_hours() == 0
    monkeypatch.setenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "bad")
    with pytest.raises(DomainError, match="TTL"):
        budget.reservation_ttl_hours()


def test_release_unknown_only_runs_when_ttl_enabled(monkeypatch):
    session = SimpleNamespace(execute=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no delete")))
    monkeypatch.setenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "0")
    assert budget.release_unknown(session) == 0
    monkeypatch.setenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "24")
    seen = {}

    class Result:
        rowcount = 2

    def execute(stmt, params):
        seen["sql"], seen["params"] = str(stmt), params
        return Result()

    assert budget.release_unknown(SimpleNamespace(execute=execute)) == 2
    assert "usage_unknown" in seen["sql"] and "created_at < :cutoff" in seen["sql"]
    assert "cutoff" in seen["params"]


def test_unknown_summary_scopes_to_visible_workspaces(monkeypatch):
    monkeypatch.setenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "12")
    seen = {}

    class Result:
        def one(self):
            return 3, Decimal("1.200000")

    def execute(stmt, params):
        seen["sql"], seen["params"] = str(stmt), params
        return Result()

    owner = SimpleNamespace(id=uuid4(), role="member")
    summary = budget.unknown_summary(SimpleNamespace(execute=execute), owner)
    assert summary["count"] == 3 and summary["ttl_hours"] == 12
    assert "ws.owner_id = :uid" in seen["sql"] and seen["params"]["uid"] == owner.id
    admin = SimpleNamespace(id=uuid4(), role="admin")
    budget.unknown_summary(SimpleNamespace(execute=execute), admin)
    assert "ws.owner_id = :uid" not in seen["sql"]
