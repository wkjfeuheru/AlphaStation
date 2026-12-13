"""Real gateway and SQL ledger, no provider connections."""

import os
import json

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_BENCH_INTEGRATION") != "1", reason="isolated benchmark stack"
)


@pytest.mark.parametrize("variant", ["fit", "probe", "ledger", "unknown", "overrun"])
def test_calibrated_reservation(factory, monkeypatch, tmp_path, variant):
    from sqlalchemy import select
    from benchmarks.execution.campaign import run_once
    from benchmarks.execution.pilot import schedule
    from benchmarks.harness.providers import OfficialDeepSeekModel
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.infrastructure.persistence.models.execution import (
        BudgetEntry,
    )

    task = schedule()[0]
    task["limits"][2] = 9000 if variant == "probe" else 10000
    limit = 9000 if variant == "ledger" else task["limits"][2]
    monkeypatch.setenv(
        "FMA_RESEARCH_BUDGET_CONFIG",
        json.dumps(
            {
                "tokens": {"limit": limit},
                "execution_ms": {"limit": 90000},
                "tool_calls": {"limit": 10},
                "recoveries": {"limit": 3},
                "cost_cny": {"limit": 0},
            }
        ),
    )
    measured = []
    sent = []

    def size(self, request):
        measured.append(1)
        return 15439

    async def complete(self, request, context):
        sent.append(request.attempt_id)
        assert request.max_output_tokens == 4096
        if variant == "unknown":
            raise RuntimeError("no usage")
        return ModelResponse(
            content='{"rows": []}',
            structured={"rows": []},
            usage=dict(
                input_tokens=9951 if variant == "overrun" else 3898, output_tokens=50
            ),
        )

    monkeypatch.setattr(OfficialDeepSeekModel, "request_size", size)
    monkeypatch.setattr(OfficialDeepSeekModel, "complete", complete)
    model = OfficialDeepSeekModel(
        model="deepseek-flash",
        api_key="offline",
        base_url="https://api.deepseek.com",
        thinking="enabled",
        reasoning_effort="high",
    )
    run = run_once(tmp_path, task, factory, model)
    assert len(measured) == 1, run.get("diagnostics")
    reservations = [s for s in run["timing"]["spans"] if s["stage"] == "budget_reserve"]
    assert len(reservations) == 1
    assert reservations[0]["ok"] == (variant not in ("probe", "ledger"))
    if variant in ("probe", "ledger"):
        assert not sent and run["requests"] == 0
        (event,) = run["budget_events"]
        assert event["dimension"] == "tokens" and event["source"] == variant
        assert event["case_id"] == "A01" and event["shortfall"] == 413
        assert event["remaining_tokens"] == 9000 and event["required_tokens"] == 9413
        assert event["budget_limit"] == 9000
        assert "offline" not in json.dumps(event)
        attempt = event["attempt_id"]
    else:
        (attempt,) = sent
    with factory() as session:
        row = session.scalar(
            select(BudgetEntry).where(
                BudgetEntry.identity == attempt, BudgetEntry.dimension == "tokens"
            )
        )
        if not sent:
            assert row is None
            return
        assert row.held == 9413
        if variant == "unknown":
            assert row.status == "held" and run["tokens"] is None
            return
        assert row.status == "settled"
        assert row.amount == run["tokens"] == (10001 if variant == "overrun" else 3948)
        assert run["usage"][0]["attempt_id"] == attempt
        assert run["budget_summary"]["underestimates"] == int(variant == "overrun")
        if variant == "fit":
            assert json.loads(run["answer"]) == {"rows": []} and not run.get("failure")
        else:
            assert (
                run["failure"] and run["diagnostics"][-1]["code"] == "budget_exceeded"
            )
