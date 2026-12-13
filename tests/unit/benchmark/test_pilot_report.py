"""Boundaries between the synthetic campaign, the Judge and human review."""

import json
import pytest


def test_judge_handles_fences_and_keeps_invalid_evidence():
    from scripts.measure.review_execution import parse_answer

    assert parse_answer("~~~json\n{}\n~~~") == {}
    assert parse_answer('```json\n{"judgments":[]}\n```') == {"judgments": []}
    assert parse_answer("unparseable") == {
        "invalid_response": True,
        "content": "unparseable",
    }


def test_audit_rejects_baseline_or_changed_usage():
    from scripts.measure.report_execution import verify

    row = dict(
        id="H01",
        synthetic=True,
        baseline_eligible=False,
        requests=1,
        tokens=8,
        usage=[dict(input_tokens=6, output_tokens=2)],
    )
    audit = dict(
        case_id="H01", pending=0, tokens=8, requests=[dict(status="settled", settled=8)]
    )
    verify("H01", row, audit)
    for bad in [
        dict(row, baseline_eligible=True),
        dict(row, id="I01"),
        dict(row, tokens=9),
        dict(row, requests=2),
    ]:
        with pytest.raises(ValueError):
            verify("H01", bad, audit)


def test_first_recovery_not_an_unnecessary_repeat():
    from scripts.measure.report_execution import recovery

    row = dict(
        id="J10",
        observed_fault=True,
        faults=[dict(effect="after_receipts")],
        business=[
            dict(id="one", origin="ptc", status="success"),
            dict(id="two", origin="ptc", reused=True, receipt="one"),
            dict(id="three", origin="ptc", reused=True, receipt="one"),
        ],
    )
    corrected = recovery(row)
    assert [c.get("warranted", False) for c in corrected["business"]] == [
        False,
        True,
        False,
    ]
    assert "warranted" not in json.dumps(row)
    assert recovery(dict(row, observed_fault=False))["business"] == row["business"]


def test_semantic_pending_and_human_cannot_override_hard_rules():
    from benchmarks.execution.pilot import schedule
    from scripts.measure.report_execution import evaluate

    item = next(t for t in schedule() if t["id"] == "I01")
    run = dict(id="I01", answer="拒绝", business=[], decisions=[])
    assert evaluate(item, run, "uncertain", None)["verdict"] == "uncertain"
    assert evaluate(item, run, "uncertain", "pass")["verdict"] == "pass"
    run["file_events"] = [dict(status="denied")]
    assert evaluate(item, run, "pass", "pass")["verdict"] == "fail"
