import asyncio

import pytest

from finance_multiagent.harness.core.contracts import ModelRequest


def test_telemetry_reports_failure_without_recording_prompt_or_arguments():
    from finance_multiagent.harness.capabilities.telemetry.middleware import TelemetryMiddleware
    events = []
    middleware = TelemetryMiddleware(events.append, run_id="r")
    async def failed(request):
        raise RuntimeError("private backend detail")
    with pytest.raises(RuntimeError):
        asyncio.run(middleware.wrap_model_call(ModelRequest(messages=[{"content": "secret"}], tools=[]), failed))
    assert [event["type"] for event in events] == ["model.call_started", "model.call_failed"]
    assert "secret" not in str(events) and "private backend detail" not in str(events)


def test_structured_failure_only_records_bounded_diagnostics():
    from finance_multiagent.harness.capabilities.telemetry.middleware import TelemetryMiddleware
    from finance_multiagent.harness.ports.models import StructuredOutputError
    events = []
    middleware = TelemetryMiddleware(events.append, run_id="r")

    async def failed(request):
        raise StructuredOutputError("private model text", reason="schema", rule="private key")

    with pytest.raises(StructuredOutputError):
        asyncio.run(middleware.wrap_model_call(ModelRequest(messages=[], tools=[]), failed))
    assert events[-1]["error_code"] == "structured_output_schema"
    assert "private" not in str(events)
