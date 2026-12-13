import pytest

from benchmarks.memory.budget import Ledger, BudgetStop
from benchmarks.memory.dataset import spec
from benchmarks.memory.report import render_report
from benchmarks.memory.attribution import attribute, compare
from benchmarks.memory.workflow import plan


def test_reconciliation_requires_same_identity(tmp_path):
    ledger = Ledger(tmp_path, spec())
    for _ in range(2):
        ledger.carry_unknown_pilot("incident", 1)
    assert ledger.summary()["held"] == 1 and ledger.summary()["spent"] == 0
    with pytest.raises(BudgetStop):
        ledger.reserve("pilot", "call", "deepseek-flash", "hash", 5000000, 10)
    ledger.path.unlink()
    with pytest.raises(BudgetStop):
        ledger.summary()
    assert not ledger.path.exists()
    Ledger(tmp_path, spec())
    with pytest.raises(BudgetStop):
        ledger.summary()


def test_report_queue_and_html(tmp_path):
    pytest.importorskip("openpyxl")
    from benchmarks.memory.annotation import import_review
    from benchmarks.memory.dataset import rows

    issue = attribute(
        {"case_id": "<script>bad()</script>", "evidence": {"G05": ["r2", "e1"]}}
    )
    assert compare([issue], [])["fixed"]
    result = render_report(
        tmp_path,
        {"retrieval": {"recall": 0.75}},
        [issue],
        {"version": "v0", "scope": "synthetic"},
    )
    assert result["gate"] == "BLOCKED"
    assert "<script>bad()" not in (tmp_path / "report.html").read_text(encoding="utf8")
    queue = list(rows(tmp_path / "badcases/review_queue.jsonl"))
    assert (
        list(import_review(tmp_path / "badcases/review_queue.xlsx", queue, ["owner"]))
        == []
    )


def test_prepare_is_non_billing(tmp_path):
    result = plan(tmp_path, spec())
    assert result["audit"] == {"ordinary": 0.20, "hitl_real": 10, "reviewer": "owner"}
    assert not (tmp_path / "campaign.sqlite").exists()
