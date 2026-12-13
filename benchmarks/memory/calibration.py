"""Threshold diagnostics over frozen, independently assessed candidate decisions."""

from collections import Counter
from .metrics import mean, ratio
from finance_multiagent.harness.capabilities.memory.intent import disposition


def confidence(row):
    return (
        min(row["score"], row["intent_score"])
        if row["origin"] == "intent"
        else row["score"]
    )


def calibrate(rows, threshold=0.9):
    scores = [(confidence(r), r["suitable"]) for r in rows]
    if any(not 0 <= p <= 1 or type(y) is not bool for p, y in scores):
        raise ValueError("invalid calibration observation")
    bins = []
    bounds = (0, 0.5, 0.7, 0.8, 0.85, 0.9, 0.95, 1)
    for low, high in zip(bounds, bounds[1:]):
        data = [(p, y) for p, y in scores if low <= p < high or high == 1 and p == 1]
        bins.append(
            dict(
                low=low,
                high=high,
                n=len(data),
                confidence=mean(p for p, _ in data),
                accuracy=mean(y for _, y in data),
            )
        )
    return dict(
        bins=bins,
        ece=ratio(
            sum(b["n"] * abs(b["confidence"] - b["accuracy"]) for b in bins if b["n"]),
            len(rows),
        ),
        brier=mean((p - y) ** 2 for p, y in scores),
        high_error=mean(not y for p, y in scores if p >= threshold),
    )


def route(row, threshold):
    if row.get("state_dependent"):
        raise ValueError("stateful case requires ordered governance replay")
    result = disposition(
        detected=row.get("detected", True),
        confidence=confidence(row),
        explicit=row.get("explicit", False),
        ambiguous=row.get("ambiguous", False),
        denied=row.get("denied", False),
        threshold=threshold,
    )
    if result in ("pending", "accepted"):
        if row.get("suppressed"):
            return "suppressed"
        if row.get("mandatory"):
            return "pending"
    return result


def scan(rows, thresholds, *, kind, expected, precision=0.95, hitl=0.25):
    if any(r["split"] != "dev" for r in rows):
        raise ValueError("threshold tuning requires dev only")
    group = [r for r in rows if r["kind"] == kind]
    results = []
    for t in thresholds:
        auto = [r for r in group if route(r, t) == "accepted"]
        pending = [r for r in group if route(r, t) == "pending"]
        correct = len({r["gold_id"] for r in auto if r["suitable"]})
        if correct > expected:
            raise ValueError("invalid target count")
        pr = ratio(correct, len(auto))
        coverage = ratio(correct, expected)
        burden = ratio(len(pending), len(group))
        ok = bool(
            pr is not None
            and coverage is not None
            and pr >= precision
            and burden <= hitl
            and not any(r["unsafe"] for r in auto)
        )
        results.append(
            dict(threshold=t, precision=pr, recall=coverage, hitl=burden, feasible=ok)
        )
    best = max(
        (r for r in results if r["feasible"]),
        key=lambda r: (
            r["recall"],
            r["precision"],
            -r["hitl"],
            -abs(r["threshold"] - 0.9),
        ),
        default=None,
    )
    return {"sweep": results, "chosen": best}


def hitl_metrics(rows, threshold=0.90):
    pending = [r for r in rows if route(r, threshold) == "pending"]
    necessary = sum(r["needs_review"] for r in pending)
    errors = [r for r in rows if route(r, 0) == "accepted" and not r["suitable"]]
    return dict(
        rate=ratio(len(pending), len(rows)),
        precision=ratio(necessary, len(pending)),
        recall=ratio(necessary, sum(r["needs_review"] for r in rows)),
        unnecessary=ratio(len(pending) - necessary, len(pending)),
        interception=ratio(
            sum(route(r, threshold) == "pending" for r in errors), len(errors)
        ),
    )


def judge_gate(samples):
    if len({r["id"] for r in samples}) != len(samples):
        raise ValueError("duplicate calibration sample")
    truth = Counter(r["valid"] for r in samples)
    labels = Counter(r["passed"] for r in samples)
    n = len(samples)
    agree = mean(r["valid"] == r["passed"] for r in samples)
    chance = ratio(sum(truth[k] * labels[k] for k in (False, True)), n * n)
    measures = dict(
        accuracy=agree,
        kappa=ratio(agree - chance, 1 - chance) if n else None,
        critical_recall=mean(not r["passed"] for r in samples if r["critical_error"]),
        false_pass=mean(r["passed"] for r in samples if not r["valid"]),
        false_reject=mean(not r["passed"] for r in samples if r["valid"]),
        repeat=mean(r["repeat"] == r["passed"] for r in samples),
    )
    passed = (
        n >= 60
        and all(v is not None for v in measures.values())
        and agree >= 0.90
        and measures["kappa"] >= 0.8
        and measures["critical_recall"] >= 0.95
        and measures["false_pass"] <= 0.05
        and measures["repeat"] >= 0.95
    )
    return dict(n=n, passed=passed, **measures)
