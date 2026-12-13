"""Offline execution only. No provider setup, credentials or online fallbacks."""

import argparse
import json
from pathlib import Path

from .analysis import save_controls
from .dataset import build, load, write
from .scenarios import exercise
from .scoring import score
from .sources import COVERED, TOOLS


def offline(out):
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(out)
    bundle = out / "dataset"
    build(bundle)
    rows = load(bundle)
    results = []
    negatives = []
    negative = positive = injected = 0
    with (out / "scripted.jsonl").open("x", encoding="utf8") as f:
        for case in rows:
            tape = exercise(case)
            result = score(case, tape)
            positive += result["verdict"] == "pass"
            injected += bool(tape["faults"])
            results.append(result)
            bad = (
                dict(tape, rows=tape["rows"][1:])
                if tape["rows"]
                else dict(tape, action="execute")
            )
            neg = score(case, bad)
            negatives.append(neg)
            negative += neg["verdict"] == "fail"
            print(
                json.dumps(
                    dict(id=case["id"], trace=tape, positive=result, negative=neg),
                    ensure_ascii=False,
                ),
                file=f,
            )
    save_controls(out, results, negatives)
    write(
        out / "coverage.json",
        {name: "synthetic" if name in COVERED else "catalog_only" for name in TOOLS},
    )
    write(
        out / "schedule.json",
        [
            {k: row[k] for k in ("id", "phase", "base", "limits", "difficulty")}
            for row in rows
        ],
    )
    write(
        out / "pending_sources.json",
        [
            {"id": row["id"], "requires": "reviewed business source"}
            for row in rows
            if row["slot"] == "pending_real"
        ],
    )
    report = dict(
        synthetic=True,
        baseline_eligible=False,
        slots_pending_real=sum(t["slot"] == "pending_real" for t in rows),
        positive=positive,
        negative=negative,
        injected=injected,
        model_requests=0,
        verified_history=False,
        ready_for_p1=False,
    )
    write(out / "verification.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["offline", "replay"])
    parser.add_argument("--history", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args()
    if opts.operation == "replay":
        from .history import replay

        if not opts.history:
            parser.error("--history required")
        report = replay(opts.history)
        if opts.out.exists():
            raise FileExistsError(opts.out)
        write(opts.out, report)
        print(json.dumps(report))
        return 0 if report["status"] == "matched_totals" else 2
    report = offline(opts.out)
    print(json.dumps(report))
    return (
        0
        if (report["positive"], report["negative"], report["injected"]) == (60, 60, 10)
        else 1
    )
