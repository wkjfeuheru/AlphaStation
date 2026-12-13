"""No live services. Exercise both benchmark transports against a Beijing clock."""

import asyncio
from datetime import datetime, timezone
import json

import httpx
import pytest

from benchmarks.memory import budget
from benchmarks.memory.budget import BEIJING, BudgetStop, Ledger, offpeak_until
from benchmarks.memory.dataset import spec
from benchmarks.memory.native import GuardedModel
from benchmarks.memory.providers import FLASH, PRO, REVIEW, Metered
from finance_multiagent.harness.core.contracts import ModelRequest, ModelResponse


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=BEIJING)


@pytest.mark.parametrize(
    "instant,until",
    [
        (at(11, 8, 59), at(11, 9)),
        (at(11, 9), None),
        (at(11, 11, 59), None),
        (at(11, 12), at(11, 14)),
        (at(11, 13, 59), at(11, 14)),
        (at(11, 14), None),
        (at(11, 17, 59), None),
        (at(11, 18), at(14, 9)),
        (at(12, 10), at(14, 9)),
        (at(13, 14), at(14, 9)),
        (at(14, 18), at(15, 9)),
        (at(14, 10).astimezone(timezone.utc), None),
        (None, None),
        (datetime(2026, 12, 13, 12), None),
    ],
)
def test_windows(instant, until):
    assert offpeak_until(instant) == until


def test_concurrent_reservations_keep_peak_bound(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(budget, "beijing_now", lambda: at(13, 10))
    cfg = spec()
    cfg.caps.total = 10
    ledger = Ledger(tmp_path, cfg)
    ledger.carry_unknown_pilot("prior", 1)

    def book(i):
        try:
            _, start = ledger.reserve_for_send(
                "annotate", str(i), PRO, "sig", 100000, 50000
            )
            return str(i), start
        except BudgetStop as error:
            assert "campaign limit" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        sent = [entry for entry in pool.map(book, range(10)) if entry]
    assert len(sent) == 4 and ledger.summary()["held"] == 10
    for ident, start in sent:
        ledger.settle(ident, 100000, 50000, "receipt", started=start)
    assert ledger.summary()["spent"] == 4.5 and ledger.summary()["held"] == 1


def test_glm_at_peak_and_deepseek_transport_error(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path, spec())
    monkeypatch.setenv("DASHSCOPE_API_KEY", "fixture")
    monkeypatch.setenv("FMA_MODEL_KEY", "fixture")
    monkeypatch.setattr(budget, "beijing_now", lambda: at(14, 10))
    requests = []

    def post(request):
        requests.append(request)
        if request.url.host == "api.deepseek.com":
            raise httpx.ReadTimeout("no usage")
        return httpx.Response(
            200,
            json=dict(
                model=REVIEW,
                usage=dict(prompt_tokens=100, completion_tokens=20),
                choices=[dict(finish_reason="stop", message=dict(content="{}"))],
            ),
        )

    client = Metered(
        ledger, "calibrate", live=True, transport=httpx.MockTransport(post)
    )
    assert client.ask("glm", REVIEW, "JSON", {}) == {}
    assert ledger.summary()["spent"] == 0.00136
    monkeypatch.setattr(budget, "beijing_now", lambda: at(14, 12))
    with pytest.raises(BudgetStop, match="usage unknown"):
        client.ask("pro", PRO, "JSON", {})
    assert ledger.summary()["blocking"] == 1 and ledger.summary()["held"] > 0
    with pytest.raises(BudgetStop):
        client.ask("another", REVIEW, "JSON", {})
    assert len(requests) == 2


@pytest.mark.parametrize(
    "end,tier",
    [
        (at(11, 13, 59), "offpeak"),
        (at(11, 14), "peak"),
        (at(11, 19), "peak"),
        (at(11, 12), "peak"),
        (None, "peak"),
    ],
)
def test_interval_and_replay(tmp_path, monkeypatch, end, tier):
    ledger = Ledger(tmp_path, spec())
    monkeypatch.setenv("FMA_MODEL_KEY", "fixture")
    clock = [at(11, 13)]
    monkeypatch.setattr(budget, "beijing_now", lambda: clock[0])
    sent = []

    def post(req):
        sent.append(req)
        assert ledger.summary()["held"] >= 0.027 * 2.048
        clock[0] = end
        return httpx.Response(
            200,
            json=dict(
                model=PRO,
                usage=dict(prompt_tokens=100, completion_tokens=20),
                choices=[dict(finish_reason="stop", message=dict(content="{}"))],
            ),
        )

    provider = Metered(
        ledger, "annotate", live=True, transport=httpx.MockTransport(post)
    )
    assert provider.ask("a", PRO, "JSON", {}) == {}
    with ledger.transaction() as db:
        row = db.execute("select * from calls").fetchone()
        usage = json.loads(row["usage"])
        assert usage["pricing"] == tier and usage["peak_nano_cny"] == 1440000
        assert row["cost"] == (720000 if tier == "offpeak" else 1440000)
    before = ledger.summary()
    clock[0] = at(14, 9)
    assert provider.ask("a", PRO, "JSON", {}) == {}
    with pytest.raises(BudgetStop, match="no request sent"):
        provider.ask("b", PRO, "JSON", {})
    assert len(sent) == 1 and ledger.summary() == before


def test_offpeak_keeps_peak_hold_and_unknown_block(tmp_path, monkeypatch):
    monkeypatch.setattr(budget, "beijing_now", lambda: at(13, 13))
    ledger = Ledger(tmp_path, spec())
    with pytest.raises(BudgetStop, match="campaign limit"):
        ledger.reserve_for_send("run", "large", FLASH, "sig", 100000000, 10)
    _, start = ledger.reserve_for_send("run", "x", FLASH, "sig", 1000, 1000)
    assert ledger.summary()["held"] == 0.01
    ledger.unknown("x")
    with pytest.raises(BudgetStop):
        ledger.reserve_for_send("annotate", "next", REVIEW, "other", 1, 1)
    ledger.settle("x", 1000, 500, "receipt", started=start)
    assert ledger.summary()["spent"] == 0.006
    ledger.reserve("run", "old", FLASH, "sig", 1000, 1000)
    ledger.settle("old", 1000, 500, "receipt")
    assert ledger.summary()["spent"] == 0.012


def test_other_prices_and_billed_override(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path, spec())
    monkeypatch.setattr(budget, "beijing_now", lambda: at(13, 10))
    for phase, model, price in (
        ("pilot", PRO, 0.036),
        ("annotate", REVIEW, 0.036),
        ("run", "text-embedding-v4", 0.0005),
    ):
        out = 0 if model == "text-embedding-v4" else 1000
        _, start = ledger.reserve_for_send(phase, model, model, "sig", 1000, out)
        assert start is None
        ledger.settle(model, 1000, out, "receipt")
        with ledger.transaction() as db:
            assert db.execute("select cost from calls where id=?", (model,)).fetchone()[
                0
            ] == budget.units(price)
    _, start = ledger.reserve_for_send("prepare", "a", PRO, "sig", 1000, 1000)
    ledger.settle("a", 1000, 1000, "receipt", started=start, billed=0.03)
    assert ledger.summary()["spent"] == 0.1025


def test_native_offpeak_then_peak_does_not_call_backend(tmp_path, monkeypatch):
    clock = [None]
    monkeypatch.setattr(budget, "beijing_now", lambda: clock[0])
    ledger = Ledger(tmp_path, spec())

    class Backend:
        model = FLASH
        calls = 0

        def request_size(self, request):
            return 500

        async def complete(self, request, context):
            self.calls += 1
            return ModelResponse(usage={"input_tokens": 100, "output_tokens": 50})

    backend = Backend()
    request = ModelRequest(messages=[], tools=[])
    for when in [None, at(11, 10), at(11, 14)]:
        clock[0] = when
        with pytest.raises(BudgetStop, match="no request sent"):
            asyncio.run(
                GuardedModel(backend, ledger, "prepare", "a").complete(request, None)
            )
    assert backend.calls == 0 and ledger.summary()["held"] == 0
    clock[0] = at(11, 18)
    asyncio.run(GuardedModel(backend, ledger, "prepare", "a").complete(request, None))
    assert backend.calls == 1 and ledger.summary()["spent"] == 0.0003
