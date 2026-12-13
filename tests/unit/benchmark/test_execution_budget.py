import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from benchmarks.harness.providers import OfficialDeepSeekModel
from finance_multiagent.harness.core.contracts import (
    ModelRequest,
    ModelResponse,
    RuntimeContext,
    RunContext,
)
from finance_multiagent.harness.runtime.model_calls import ModelGateway
from finance_multiagent.shared.errors import DomainError


def model():
    return OfficialDeepSeekModel(
        model="deepseek-flash",
        api_key="offline",
        base_url="https://api.deepseek.com",
        thinking="enabled",
        reasoning_effort="high",
    )


def test_calibration_scope_and_integer_rounding():
    from benchmarks.execution.budget import (
        estimator_for,
        estimate_input,
        CALIBRATED,
        DEFAULT,
    )

    live = model()
    assert estimator_for(live) == CALIBRATED
    assert estimate_input(15439, CALIBRATED) == 5317
    assert [estimate_input(256 + n, CALIBRATED) for n in range(5)] == [
        256,
        257,
        257,
        257,
        258,
    ]
    for other in (
        replace(live, thinking="disabled"),
        replace(live, reasoning_effort="low"),
        replace(live, model="other"),
        replace(live, base_url="https://example.org"),
        SimpleNamespace(model="deepseek-flash"),
    ):
        assert estimator_for(other) == DEFAULT
        assert estimate_input(15439, estimator_for(other)) == 15439


def test_gateway_still_rejects_oversized_window_before_reservation(monkeypatch):
    from benchmarks.execution.runner import ProbeModel

    monkeypatch.setattr(OfficialDeepSeekModel, "request_size", lambda self, r: 15439)
    probe = ProbeModel(model(), [8, 10, 30000, 90])
    gateway = ModelGateway(probe, ledger=object(), tier="standard", window=15000)
    ctx = RuntimeContext(RunContext("w", "u", "r", "n", "main"))
    with pytest.raises(ValueError, match="context limit"):
        asyncio.run(gateway.complete(ModelRequest([], []), ctx))
    assert not probe.requests and not probe.budget_events


def test_known_overrun_carries_usage_for_gateway_settlement(monkeypatch):
    from benchmarks.execution.runner import ProbeModel

    async def reply(self, r, ctx):
        return ModelResponse(
            content="ok", usage={"input_tokens": 9500, "output_tokens": 501}
        )

    monkeypatch.setattr(OfficialDeepSeekModel, "request_size", lambda self, r: 15439)
    monkeypatch.setattr(OfficialDeepSeekModel, "complete", reply)
    probe = ProbeModel(model(), [8, 10, 10000, 90])
    with pytest.raises(DomainError) as exc:
        asyncio.run(probe.complete(ModelRequest([], []), None))
    assert exc.value.usage["input_tokens"] == 9500
    assert probe.tokens == 10001
    assert probe.usage[0]["input_error"] == 5317 - 9500


def test_history_requires_settled_usage_and_known_protocol():
    from benchmarks.execution.budget import replay

    cfg = dict(
        model="deepseek-flash",
        thinking="enabled",
        reasoning_effort="high",
        max_output_tokens=4096,
    )
    entry = dict(
        case_id="A01",
        tokens=4100,
        pending=0,
        requests=[dict(reserved=19535, settled=4100, status="settled")],
    )
    run = dict(id="A01", usage=[dict(input_tokens=3898, output_tokens=202)])
    result = replay(cfg, [entry], {"A01": run})
    assert result["summary"]["estimated_input"] == 5317
    assert result["summary"]["underestimates"] == 0
    for broken in (
        dict(entry, pending=1),
        dict(entry, tokens=999),
        dict(entry, requests=[]),
    ):
        with pytest.raises(ValueError):
            replay(cfg, [broken], {"A01": run})
    with pytest.raises(ValueError):
        replay(dict(cfg, model="other"), [entry], {"A01": run})
    with pytest.raises(ValueError):
        replay(dict(cfg, budget_estimator="already_calibrated"), [entry], {"A01": run})


def test_window_contains_full_utf8_payload_and_quote_has_no_text():
    import json
    from benchmarks.execution.runner import ProbeModel
    from finance_multiagent.infrastructure.models.openai import payload

    backend = model()
    probe = ProbeModel(backend, [1, 1, 30000, 90], "A01")
    request = ModelRequest(
        [dict(role="user", content="中文输入")], [], response_schema={"type": "object"}
    )
    wire = payload(request, backend.model)
    wire.update(backend._wire_options(wire))
    size = len(json.dumps(wire, ensure_ascii=False).encode())
    assert probe.request_size(request) == size + 256
    quote = probe.quote("first", probe.request_size(request), 4096)
    assert quote["estimated_input_tokens"] == (size + 2) // 3 + 256
    probe.requests = 1
    with pytest.raises(DomainError, match="MODEL_CALL_LIMIT"):
        probe.quote("next", size + 256, 4096)
    (event,) = probe.budget_events
    assert event["dimension"] == "model_calls" and event["attempt_id"] == "next"
    assert "中文输入" not in str(event)


def test_report_distinguishes_time_and_token_limit_and_checks_the_hold():
    from scripts.measure.execution_findings import findings
    from scripts.measure.report_execution import verify

    row = dict(
        triggered=False,
        elapsed_ms=25,
        error="quota_exceeded",
        tokens=100,
        cleaned=True,
        budget_dimension="execution_ms",
    )
    score = dict(id="A01", verdict="fail", failures=[], issues=[])
    assert findings(score, row, [8, 10, 30000, 90])["rules"] == ["R01", "R11"]
    run = dict(
        id="A01",
        synthetic=True,
        baseline_eligible=False,
        requests=1,
        tokens=100,
        usage=[
            dict(
                input_tokens=80,
                output_tokens=20,
                required_tokens=4196,
                estimated_input_tokens=100,
                reserved_output_tokens=4096,
            )
        ],
    )
    audit = dict(
        case_id="A01",
        pending=0,
        tokens=100,
        requests=[dict(status="settled", settled=100, reserved=4296)],
    )
    with pytest.raises(ValueError):
        verify("A01", run, audit)


def test_provider_failure_with_known_usage_still_counts(monkeypatch):
    from benchmarks.execution.runner import ProbeModel

    async def fail(self, request, context):
        exc = RuntimeError("transport error")
        exc.usage = {"input_tokens": 130, "output_tokens": 44}
        raise exc

    monkeypatch.setattr(OfficialDeepSeekModel, "complete", fail)
    probe = ProbeModel(model(), [8, 10, 30000, 90])
    with pytest.raises(RuntimeError):
        asyncio.run(probe.complete(ModelRequest([], []), None))
    assert probe.tokens == 174 and probe.usage[0]["input_tokens"] == 130
