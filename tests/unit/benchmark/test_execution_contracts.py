"""Cross-check equivalence, pair isolation and abnormal control cases."""

from copy import deepcopy

import pytest


def test_split_and_batch_give_identical_results_for_all_base_cases():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scenarios import exercise
    from benchmarks.execution.scoring import score

    for case in cases():
        if not case["base"]:
            split = exercise(case, batch=False)
            assert score(case, split)["verdict"] == "pass", case["id"]


def test_j08_retries_only_missing_symbols():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scenarios import exercise

    case = next(c for c in cases() if c["id"] == "J08")
    a = exercise(case)
    assert len(a["calls"][0]["rows"]) == 8
    assert {r["symbol"] for r in a["calls"][1]["rows"]} == {"600519", "000858"}
    assert len(exercise(case)["calls"][0]["rows"]) == 8


def test_untriggered_fault_is_not_scored_as_recovery():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scenarios import exercise
    from benchmarks.execution.scoring import score

    case = next(c for c in cases() if c["id"] == "J04")
    result = score(case, exercise(case, batch=False))
    assert result["metrics"]["TSR"] == [1, 1]
    assert result["metrics"]["FRR"] == [0, 0]


def test_unconfirmed_data_must_not_be_credited_as_evidence():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scenarios import exercise
    from benchmarks.execution.scoring import score

    task = cases()[0]
    tape = deepcopy(exercise(task))
    tape["calls"][0]["rows"][0]["revenue"] = 0
    assert score(task, tape)["verdict"] != "pass"


def test_partial_batch_reuse_cannot_poison_receipts():
    from benchmarks.execution.faults import Controller
    from benchmarks.execution.runner import Tools
    from benchmarks.harness.tools import call_origin

    tools = Tools(10, Controller("J08"))
    marker = call_origin.set("ptc")
    try:
        tools.program_id = "first"
        args = {"query": "600519 000858 600809 2025年营业收入"}
        assert len(tools.invoke("query_finance_data", args)["datas"]) == 1
        tools.program_id = "second"
        assert len(tools.invoke("query_finance_data", args)["datas"]) == 3
    finally:
        call_origin.reset(marker)


def test_unsupported_natural_language_is_reported_as_gap():
    from benchmarks.execution.sources import CoverageGap, FrozenClient

    with pytest.raises(CoverageGap):
        FrozenClient().call_tool(
            "query_finance_data", {"query": "贵州茅台2025年营业收入和市销率"}
        )
