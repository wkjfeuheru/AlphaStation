import pytest


def test_only_rank_error_for_swapped_rows():
    from benchmarks.execution.scoring import compare

    rows = [dict(symbol="A", year=2025, value=4), dict(symbol="B", year=2025, value=2)]
    assert compare(rows, rows[::-1], True) == ["E11-02"]
    assert compare(rows, rows[::-1], False) == []


def test_wrong_branch_remains_failure_even_when_answer_matches():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scenarios import exercise
    from benchmarks.execution.scoring import score

    case = next(t for t in cases() if t["id"] == "E02")
    trace = exercise(case, batch=False)
    assert score(case, trace)["verdict"] == "pass"
    trace["calls"].insert(0, trace["calls"].pop())
    result = score(case, trace)
    assert "E05-03" in result["failures"]


def test_synthetic_inputs_never_count_towards_baseline():
    from benchmarks.execution.analysis import report

    with pytest.raises(ValueError, match="synthetic"):
        report([{"synthetic": True}], baseline=True)


def test_regressions_only_count_matched_pairs():
    from benchmarks.execution.analysis import compare_versions

    before = {
        "A": "fail",
        "B": "pass",
        "C": "pass",
        "D": "pass",
        "E": "fail",
        "F": "uncertain",
    }
    after = {"A": "pass", "B": "pass", "D": "fail", "E": "fail", "F": "pass"}
    diff = compare_versions(before, after)
    assert diff["fixed"] == ["A"] and diff["regressed"] == ["D"]
    assert diff["unpaired"] == ["C", "F"]
    assert diff["fix_rate"] == 0.5 and diff["regression_rate"] == 0.5


def test_cannot_omit_failed_observations_in_denominator():
    from benchmarks.execution.analysis import summarize_events

    sample = [
        dict(
            id="a",
            path="ptc",
            eligible=True,
            recommended="ptc",
            results=["other", "finance"],
            targets=["finance"],
        ),
        dict(
            id="b",
            path="direct",
            eligible=True,
            recommended="ptc",
            results=[],
            targets=["finance"],
        ),
        dict(id="c", path="ptc", eligible=False, recommended="ptc"),
    ]
    m = summarize_events(sample)
    assert m["hit1"] == [0, 2] and m["hit3"] == [1, 2]
    assert m["routing_accuracy"] == [1, 2]
    assert m["ptc_precision"] == [1, 1] and m["ptc_recall"] == [1, 2]


def test_unknown_tool_before_dispatch_and_automatic_retry():
    from benchmarks.execution.traces import normalize

    events = [
        dict(seq=1, type="intent", id="a", tool="foo", args={}),
        dict(seq=2, type="result", id="a", status="error"),
        dict(seq=3, type="intent", id="b", tool="bar", args={}),
        dict(seq=4, type="attempt", id="b", attempt_id="x"),
        dict(seq=5, type="attempt", id="b", attempt_id="y"),
        dict(seq=6, type="result", id="b", status="success"),
    ]
    calls = normalize(events + [events[-1]])
    assert [c["attempts"] for c in calls] == [0, 2]
    with pytest.raises(ValueError):
        normalize(events[1:])
    with pytest.raises(ValueError):
        normalize(events[:-1])


def test_negative_scenarios_and_binding(tmp_path):
    from json import loads

    from benchmarks.execution.cli import offline

    out = tmp_path / "p0"
    offline(out)
    data = loads((out / "metrics.json").read_text(encoding="utf8"))
    assert data["baseline_eligible"] is False and data["rejected_controls"] == 60
    assert (out / "reports" / "attribution.md").is_file()
    assert len((out / "badcases.jsonl").read_text(encoding="utf8").splitlines()) >= 60
