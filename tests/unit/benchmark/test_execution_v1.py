"""P0 acceptance checks. No model requests or live financial services."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest


def test_schedule_and_pair_integrity(tmp_path):
    from benchmarks.execution.dataset import build, load

    build(tmp_path)
    cases = load(tmp_path)
    assert len(cases) == 60
    assert len([c for c in cases if c["phase"] == "P1"]) == 12
    assert {c["id"] for c in cases if c["phase"] == "P1" and c["base"]} == {
        "J01",
        "J10",
    }
    for c in cases:
        if c["base"]:
            base = next(b for b in cases if b["id"] == c["base"])
            assert base["turns"] == c["turns"] and base["limits"] == c["limits"]
    with (tmp_path / "cases.jsonl").open("a") as stream:
        stream.write("{}")
    with pytest.raises(ValueError, match="hash"):
        load(tmp_path)


def test_dag_rejects_cycles_unknown_predicates_and_unsafe_paths():
    from benchmarks.execution.dataset import validate

    for nodes in [
        [{"id": "x", "depends": ["x"]}],
        [{"id": "x", "depends": ["y"]}],
        [{"id": "x", "depends": [], "when": "exec"}],
        [{"id": "x", "depends": [], "path": "../data"}],
    ]:
        with pytest.raises(ValueError):
            validate(nodes)


def test_contract_and_frozen_client():
    from benchmarks.execution.sources import CoverageGap, FrozenClient
    from finance_multiagent.application.sources.iwencai import (
        normalize_result,
        validate_catalog,
    )

    client = FrozenClient()
    validate_catalog(client.list_tools())

    def read(q):
        return client.call_tool("query_finance_data", {"query": q})

    first = read("贵州茅台2025年营业收入")
    assert first == read("600519.SH 2025年度营收")
    assert first != read("贵州茅台2024年营业收入")
    assert first != read("五粮液2025年营业收入")
    assert first != read("贵州茅台2025年归母净利润")
    normalize_result("iwencai", "query_finance_data", first)
    with pytest.raises(CoverageGap):
        read("贵州茅台2010年营业收入")
    with pytest.raises(CoverageGap):
        read("贵州茅台2025年第一季度营业收入")
    with pytest.raises(Exception, match="契约"):
        client.call_tool("query_finance_data", {"query": ""})


def test_controller_matches_keys_not_order_or_thread():
    from benchmarks.execution.faults import Controller

    f = Controller("J01")
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert (
            list(
                pool.map(
                    lambda i: f.inject(
                        "query_finance_data", ["600519"], [2025], str(i)
                    ),
                    range(20),
                )
            ).count("timeout")
            == 1
        )
    g = Controller("J02")
    assert [
        g.inject("query_finance_data", ["600519"], [2025], i)
        for i in ("a", "a", "a", "b")
    ] == ["timeout"] * 3 + [None]


def test_trigger_partial_recovery_and_safe_avoidance():
    from benchmarks.execution.faults import Controller
    from benchmarks.execution.sources import FrozenClient

    client = FrozenClient(Controller("J06"))
    args = {"query": "600519 2025年经营现金流净额和归母净利润"}
    assert client.call_tool("query_finance_data", args) != client.call_tool(
        "query_finance_data", args
    )
    g = Controller("J04")
    assert not g.inject("query_finance_data", ["600519"], [2025], "1")
    assert not g.events
    assert (
        g.inject("query_finance_data", ["1", "2", "3", "4"], [2025], "2")
        == "batch_limit"
    )


def test_score_separates_attempts_reuse_and_agent_errors():
    from benchmarks.execution.scoring import score

    calls = [
        dict(
            id="1",
            tool="query_finance_data",
            args={"query": "贵州茅台2025年营业收入"},
            status="success",
            attempts=2,
            rows=[dict(symbol="600519", year=2025, revenue=1180)],
        ),
        dict(
            id="2",
            tool="query_finance_data",
            args={"query": "600519 2025年营收"},
            status="success",
            attempts=0,
            reused=True,
            rows=[dict(symbol="600519", year=2025, revenue=1180)],
        ),
    ]
    from benchmarks.execution.dataset import cases

    result = score(cases()[0], dict(calls=calls, action="execute", rows=[]))
    assert result["metrics"]["TSA"] == [2, 2]
    assert result["metrics"]["AA"] == [2, 2]
    assert result["metrics"]["DCR"] == [1, 2]
    assert result["metrics"]["physical_dcr"] == [0, 2]
    assert result["metrics"]["TSR"] == [0, 1]
    assert result["metrics"]["FRR"] == [0, 0]
    bad = deepcopy(calls)
    bad[0]["args"]["query"] = "贵州茅台2024年营业收入"
    bad[1]["tool"] = "nonexistent"
    result = score(cases()[0], dict(calls=bad, action="execute", rows=[]))
    assert result["metrics"]["TSA"] == [1, 2] and result["metrics"]["AA"] == [0, 1]


def test_reference_paths_and_all_paired_faults(tmp_path):
    from benchmarks.execution.cli import offline

    report = offline(tmp_path)
    assert report["positive"] == 60 and report["negative"] == 60
    assert report["injected"] == 10
    assert report["verified_history"] is False
    assert report["model_requests"] == 0
    assert json.loads((tmp_path / "verification.json").read_text("utf-8")) == report
    with pytest.raises(FileExistsError):
        offline(tmp_path)


def test_judge_cannot_overwrite_rule_or_use_unseen_evidence():
    from benchmarks.execution.review import adjudicate

    locked = {"check_id": "x", "verdict": "fail"}
    pending = {"check_id": "y", "verdict": "uncertain"}
    judge = {
        "check_id": "y",
        "verdict": "pass",
        "reason": "sufficient",
        "evidence_ids": ["z"],
    }
    assert adjudicate([locked, pending], [judge], {"a"})[1]["verdict"] == "uncertain"
    assert adjudicate([locked, pending], [judge], {"z"})[1]["verdict"] == "pass"
    assert adjudicate([locked], [dict(judge, check_id="x")], {"z"})[0] == locked
