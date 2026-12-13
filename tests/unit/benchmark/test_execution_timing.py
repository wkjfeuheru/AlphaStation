import pytest

from benchmarks.execution.timing import TaskTiming
from scripts.measure.execution_exports import timing_table


def test_failed_reservation_and_failed_sandbox_are_reported_without_fake_generation(
    monkeypatch,
):
    ticks = iter([0.0, 0.004, 0.007, 0.010])
    monkeypatch.setattr("benchmarks.execution.timing.monotonic", lambda: next(ticks))
    timing = TaskTiming()
    with pytest.raises(TimeoutError):
        with timing.measure("budget_reserve"):
            raise TimeoutError
    timing.finish(
        [
            {"type": "sandbox.failed", "submit_ms": 3, "wait_ms": 0},
            {"type": "sandbox.cleanup_failed"},
        ]
    )
    assert timing.data["runner_ms"] == 10
    assert timing.data["spans"] == [
        {"stage": "budget_reserve", "start_ms": 4, "duration_ms": 3, "ok": False}
    ]
    assert timing.data["sandbox_ms"] == dict(
        submit=3, wait=0, cleanup=0, cleanup_failures=1
    )
    assert timing_table([]) == []
    line = timing_table([dict(case_id="test", timing=timing.data)])[-1]
    assert line.startswith("| test | — | — |") and "3.0" in line


def test_model_start_is_first_request_not_total(monkeypatch):
    ticks = iter([0.0, 0.025, 0.050, 0.071, 0.083, 0.085])
    monkeypatch.setattr("benchmarks.execution.timing.monotonic", lambda: next(ticks))
    timing = TaskTiming()
    for _ in range(2):
        with timing.measure("model"):
            pass
    timing.finish([])
    assert timing.data["totals_ms"]["model"] == 37
    assert timing_table([dict(case_id="test", timing=timing.data)])[-1].startswith(
        "| test | — | 25.0 |"
    )
