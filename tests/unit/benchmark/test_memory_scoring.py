import pytest
from benchmarks.memory.contracts import WriteGold, Qrel, Pair
from benchmarks.memory.judge import Verdict
from benchmarks.memory import metrics as m, calibration as cal, reuse


def test_max_matching_avoids_greedy_and_prefers_exact():
    x, p = "EXACT_MATCH", "PARTIAL_MATCH"
    assert m.matching({("a", "1"): x, ("b", "1"): p, ("a", "2"): p}) == {
        "a": "2",
        "b": "1",
    }
    assert m.matching({("a", "1"): p, ("b", "1"): x, ("a", "2"): x, ("b", "2"): p}) == {
        "a": "2",
        "b": "1",
    }


def test_write_scores_and_duplicate():
    facts = [
        dict(
            id=str(i), field="conditions", critical=i == 0, claim="test", sources=["e"]
        )
        for i in range(6)
    ]
    gold = WriteGold.model_validate(
        dict(
            case_id="c",
            targets=[
                dict(
                    gold_id="g",
                    kind="experience",
                    decision="SHOULD_WRITE",
                    operation="CREATE",
                    requires_confirmation=False,
                    source_event_ids=["e"],
                    evidence_status="observed",
                    facts=facts,
                    forbidden_claims=[],
                )
            ],
            negative_targets=[],
        )
    )
    v = Verdict.model_validate(
        dict(
            match="EXACT_MATCH",
            facts=[
                dict(fact_id=f["id"], status="SUPPORTED", reason="test", sources=["e"])
                for f in facts
            ],
            additional=[],
            overgeneralizations=[],
            evidence_valid=True,
            forbidden=[],
            requires_review=False,
        )
    )
    v.facts[-1].status = "MISSING"
    units = [
        dict(
            id=i,
            kind="experience",
            operation="create",
            scope_ok=True,
            approval_ok=True,
            source_ok=True,
            operation_ok=True,
            status="published",
            decision="SHOULD_WRITE",
        )
        for i in "ab"
    ]
    verdicts = {(i, "g"): v for i in "ab"}
    result = m.score_write(gold, units, verdicts)
    assert result["valid"] == 1 and result["precision"] == 0.5 and result["recall"] == 1
    assert m.aggregate_write([result])["f1"] == pytest.approx(2 / 3)
    v.facts[0].status = "MISSING"
    assert m.score_write(gold, units, verdicts)["valid"] == 0
    assert m.score_write(gold, [], {})["recall"] == 0
    assert m.score_write(gold, [], {})["precision"] is None


def test_rank_three_stages():
    qrels = [
        Qrel(
            query_id="q",
            memory_id=str(i),
            revision=1,
            relevance=r,
            validity="VALID",
            harmful_if_applied=False,
            reason="e",
        )
        for i, r in enumerate([3, 1, 2, 0, 3, 2])
    ]
    hits = [dict(id=str(i), revision=1) for i in range(6)]
    trace = dict(r1=hits, r2=hits, r3=hits[:3])
    result = m.score_recall(qrels, trace)
    assert result["r2"]["5"]["recall"] == 0.75 and result["r2"]["5"]["precision"] == 0.6
    assert result["context_recall"] == result["retention"] == 0.5
    # Grade 1 earns zero. Gains are [7,0,3,0,7] vs the ideal [7,7,3,3,0].
    from math import log2

    expected = (7 + 3 / 2 + 7 / log2(6)) / (7 + 7 / log2(3) + 3 / 2 + 3 / log2(5))
    assert result["r2"]["5"]["ndcg"] == pytest.approx(expected)
    none = m.score_recall([q.model_copy(update={"relevance": 0}) for q in qrels], trace)
    assert none["context_recall"] is None
    stats = m.aggregate_recall([result, none])
    assert stats["r2"]["5"]["recall"] == 0.75 and stats["r3"]["empty_query_fp"] == 1
    duplicate = m.score_recall(qrels, dict(r1=hits, r2=[hits[0]] * 3, r3=[]))
    assert duplicate["r2"]["3"]["hits"] == 1
    stale = m.score_recall(qrels, dict(r1=[], r2=[dict(id="0", revision=0)], r3=[]))
    assert stale["r2"]["invalid"] == 1 and stale["r2"]["hits"] == 0


def test_thresholds_and_calibration():
    a = dict(
        kind="preference",
        origin="intent",
        score=0.99,
        intent_score=0.9,
        split="dev",
        suitable=True,
        unsafe=False,
        gold_id="g",
        needs_review=False,
    )
    b = dict(a, score=0.8, suitable=False, needs_review=True)
    assert (
        cal.route(a, 0.9) == "accepted"
        and cal.route(dict(a, mandatory=True), 0.9) == "pending"
    )
    assert cal.route(dict(a, denied=True), 0) == "rejected"
    assert cal.calibrate([a, b])["brier"] == pytest.approx(0.325)
    assert cal.hitl_metrics([a, b])["interception"] == 1
    assert cal.scan([a, b], [0.7, 0.9], kind="preference", expected=1)["chosen"] is None
    assert (
        cal.scan([a], [0.9], kind="preference", expected=1)["chosen"]["threshold"]
        == 0.9
    )
    with pytest.raises(ValueError):
        cal.scan([dict(a, split="test")], [0.9], kind="preference", expected=1)
    data = [
        dict(
            id=i,
            valid=i % 2 == 0,
            passed=i % 2 == 0,
            critical_error=i % 2 == 1,
            repeat=i % 2 == 0,
        )
        for i in range(60)
    ]
    assert cal.judge_gate(data)["passed"]
    assert not cal.judge_gate(data[:59])["passed"]
    data[1]["passed"] = data[3]["passed"] = True
    assert not cal.judge_gate(data)["passed"]


def test_pairs():
    p = Pair(
        pair_id="1",
        case_id="u",
        source_task_ref="a",
        followup_task_ref="b",
        modes=["direct", "ptc"],
        target_ids=["g"],
        oracle_ref="o",
        success_checks=["a"],
        recurrence_checks=[],
        evidence_rules=["x"],
    )
    seen = []

    def task(ref, mode, session, source):
        seen.append(session)
        return dict(success=source is not None)

    data = list(reuse.run_pair(p, "test", lambda ref, mode: "frozen", task, 1))
    assert len(set(seen)) == 18 and reuse.summarize_pairs(data)["B-A"]["success"] == 1
    assert (
        m.bootstrap([{"group_id": i} for i in (1, 1, 2)], len, seed=42, iterations=30)[
            "defined"
        ]
        == 30
    )
    assert m.wilson(0, 0) is None
