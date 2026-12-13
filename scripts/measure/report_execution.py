"""Re-score a complete synthetic pilot without any network or model calls."""

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from statistics import mean, median
from hashlib import sha256

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from benchmarks.execution.analysis import summarize_events  # noqa: E402
from benchmarks.execution.budget import summarize as budget_summary  # noqa: E402
from benchmarks.execution.pilot import PILOT, adjudicate_case, reconcile  # noqa: E402
from benchmarks.execution.review import calibration, judge_key  # noqa: E402
from benchmarks.execution.precision import VERSION as PRECISION_VERSION  # noqa: E402
from benchmarks.execution.scoring import aggregate  # noqa: E402
from benchmarks.execution.sources import fixture, definitions, UNITS, SNAPSHOT_VERSION  # noqa: E402
from benchmarks.execution.delivery import VERSION as DELIVERY_VERSION, contracts  # noqa: E402
from scripts.measure.execution_exports import export, link_budget  # noqa: E402
from scripts.measure.execution_findings import findings  # noqa: E402
from scripts.measure.review_execution import MODEL, CRITERIA, question, verdict  # noqa: E402


def read(path):
    return json.loads(path.read_text("utf8"))


def digest(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def verify(key, r, audit):
    used = [u["input_tokens"] + u["output_tokens"] for u in r["usage"]]
    receipts = audit["requests"]
    if (
        r["id"] != key
        or r["synthetic"] is not True
        or r["baseline_eligible"] is not False
        or audit["case_id"] != key
        or audit["pending"] != 0
        or sum(used) != audit["tokens"]
        or r["tokens"] != sum(used)
        or r["requests"] != len(used)
        or len(receipts) != len(used)
        or any(
            "required_tokens" in u
            and (
                e.get("reserved") != u["required_tokens"]
                or u["required_tokens"]
                != u["estimated_input_tokens"] + u["reserved_output_tokens"]
            )
            for e, u in zip(receipts, r["usage"])
        )
        or any(
            e["status"] != "settled" or e["settled"] != n
            for e, n in zip(receipts, used)
        )
    ):
        raise ValueError(f"{key}: evidence or usage mismatch")


def recovery(r):
    """The first reused receipt after the J10 delivery fault is necessary for recovery."""
    if (
        r["id"] != "J10"
        or not r.get("observed_fault")
        or not any(f["effect"] == "after_receipts" for f in r["faults"])
    ):
        return r
    calls = [dict(c) for c in r["business"]]
    prior = set()
    for c in calls:
        if c.get("reused") and c.get("receipt") in prior:
            c["warranted"] = True
            break
        if c.get("origin") == "ptc" and c.get("status") == "success":
            prior.add(c["id"])
    return dict(r, business=calls)


def evaluate(t, r, judge, human):
    decision = human or judge
    manual = None
    if t["id"] in CRITERIA and decision in ("pass", "fail"):
        manual = dict(
            action=t["action"], verified=decision == "pass" and bool(r.get("answer"))
        )
    return adjudicate_case(t, recovery(r), manual)


def review(root, t, r):
    key = t["id"]
    if key not in CRITERIA or not r["answer"]:
        return None, 0
    packet = question(key, t["turns"][-1], r["answer"])
    identity = judge_key("p1", packet, MODEL, "blind-v1", CRITERIA, "1")
    path = root / "judge" / key / (identity + ".json")
    if not path.exists():
        return None, None
    j = read(path)
    if (
        j["input_hash"] != identity
        or j["model"] != MODEL
        or verdict(packet, j["data"]) != j["verdict"]
    ):
        raise ValueError("judge evidence mismatch")
    return j["verdict"], j["usage"]["total_tokens"]


def search(t, r):
    feedback = {e["id"]: e["content"] for e in r["feedback"]}
    for d in r["decisions"]:
        if d["name"] == "tool_search" and t["symbols"]:
            try:
                found = [e["name"] for e in json.loads(feedback[d["id"]])]
            except (ValueError, KeyError, TypeError):
                yield {}
            else:
                yield dict(targets=t["nodes"][0]["tools"], results=found)


def stats(seq):
    return dict(
        total=sum(seq),
        avg=mean(seq),
        p50=median(seq),
        p95=sorted(seq)[math.ceil(0.95 * len(seq)) - 1],
    )


def build(root, human):
    manifest = read(root / "experiment.json")
    tasks = read(root / "schedule.json")
    legacy = "snapshot_version" not in manifest
    if not legacy and (
        manifest["snapshot_version"] != SNAPSHOT_VERSION
        or manifest["delivery_version"] != DELIVERY_VERSION
        or manifest["schema_hash"] != digest(contracts(tasks))
        or manifest["schema_hash"] != digest(read(root / "delivery.json"))
        or manifest["units_hash"] != digest(UNITS)
        or manifest["units_hash"] != digest(read(root / "units.json"))
    ):
        raise ValueError("snapshot units or output schema changed")
    if (
        manifest["non_baseline"] is not True
        or manifest["p2"] is not False
        or tuple(manifest["schedule"]) != PILOT
        or tuple(t["id"] for t in tasks) != PILOT
        or manifest["tasks_hash"] != digest(tasks)
        or manifest["snapshot_hash"] != digest(fixture())
        or manifest["catalog_hash"] != digest(definitions(legacy=legacy))
        or any(
            t["slot"] != "independent_synthetic" or not t["synthetic"] for t in tasks
        )
    ):
        raise ValueError("expected frozen independent pilot")
    if any(
        k not in PILOT or v not in ("pass", "fail", "uncertain")
        for k, v in human.items()
    ):
        raise ValueError("invalid review")
    records = [read(root / (key + ".json")) for key in PILOT]
    audits = link_budget(tasks, records, read(root / "budget-audit.json"))
    rules = []
    rows = []
    scores = []
    queries = []
    pairs = []
    for t, r, audit in zip(tasks, records, audits, strict=True):
        key = t["id"]
        verify(key, r, audit)
        if not legacy and r.get("delivery_version") != DELIVERY_VERSION:
            raise ValueError("missing delivery version")
        rules.append(adjudicate_case(t, recovery(r)))
        judge, cost = review(root, t, r)
        if judge and human.get(key) in ("pass", "fail"):
            pairs.append((human[key], judge))
        a = evaluate(t, r, judge, human.get(key))
        calls = reconcile(r)
        queries.extend(search(t, r))
        sandbox = r["sandbox"]
        programs = [s["sandbox_id"] for s in sandbox if s["type"] == "sandbox.started"]
        cleaned = [s["sandbox_id"] for s in sandbox if s["type"] == "sandbox.cleaned"]
        usage = r["usage"]
        row = dict(
            id=key,
            level=t["difficulty"],
            base=t["base"],
            verdict=a["verdict"],
            human=human.get(key),
            judge=judge,
            judge_tokens=cost,
            answer=bool(r["answer"]),
            requests=r["requests"],
            input_tokens=sum(u["input_tokens"] for u in usage),
            output_tokens=sum(u["output_tokens"] for u in usage),
            tokens=r["tokens"],
            elapsed_ms=r["elapsed_ms"],
            wall_ms=r["wall_ms"],
            model_ms=sum(u["elapsed_ms"] for u in usage),
            sandbox_ms=sum(
                s["elapsed_ms"] for s in sandbox if s["type"] == "sandbox.finished"
            ),
            programs=len(programs),
            cleaned=sorted(programs) == sorted(cleaned),
            logical=len(calls),
            physical=sum(c["attempts"] for c in calls),
            reused=sum(bool(c.get("reused")) for c in calls),
            error=next(
                (d["code"] for d in r.get("diagnostics", []) if d["code"]), None
            ),
            triggered=bool(r["faults"]),
            observed=r["observed_fault"],
            record_hash=digest(r),
        )
        if "budget_events" in r:
            events = r["budget_events"]
            row["budget_dimension"] = events[-1]["dimension"] if events else None
            row["input_underestimates"] = budget_summary(usage)["underestimates"]
            row["budget_rejections"] = len(events)
        rows.append(row)
        scores.append(
            dict(
                a,
                evidence=key + ".json",
                triage=findings(a, row, t["limits"]),
                review_required=human.get(key) not in ("pass", "fail")
                or human.get(key) != a["verdict"],
            )
        )
    groups = dict(all=aggregate(scores))
    partitions = {}
    for score, row in zip(scores, rows, strict=True):
        for label in ("fault" if row["base"] else "base", row["level"], row["id"][0]):
            partitions.setdefault(label, []).append(score)
    groups.update({k: aggregate(v) for k, v in partitions.items()})
    totals = {
        k: sum(r[k] for r in rows)
        for k in (
            "answer",
            "requests",
            "input_tokens",
            "output_tokens",
            "model_ms",
            "sandbox_ms",
            "programs",
            "logical",
            "physical",
            "reused",
        )
    }
    totals["judge_tokens"] = (
        sum(r["judge_tokens"] for r in rows)
        if all(r["judge_tokens"] is not None for r in rows)
        else None
    )
    totals["judge_requests"] = sum(r["judge"] is not None for r in rows)
    totals["unresolved"] = [r["id"] for r in rows if r["verdict"] == "uncertain"]
    totals["human_reviews"] = len(human)
    totals["cleanup_verified"] = all(r["cleaned"] for r in rows)
    return dict(
        baseline_eligible=False,
        experiment=digest(manifest),
        precision=PRECISION_VERSION,
        report_version=sha256(Path(__file__).read_bytes()).hexdigest(),
        cost_cny=None,
        totals=totals,
        groups=groups,
        budget_estimates=budget_summary([u for r in records for u in r["usage"]]),
        budget_rejections=[
            event for r in records for event in r.get("budget_events", [])
        ],
        calibration=calibration(pairs),
        search=summarize_events(queries),
        missing_search=sum(not q for q in queries),
        distribution={
            k: stats([r[k] for r in rows]) for k in ("tokens", "elapsed_ms", "wall_ms")
        },
        rows=rows,
        scores=scores,
        rule_results=rules,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--human", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args()
    result = build(opts.directory, read(opts.human) if opts.human else {})
    out = opts.out
    out.mkdir(parents=True, exist_ok=False)
    (out / "metrics.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8"
    )
    with (out / "runs.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        table = csv.DictWriter(stream, fieldnames=list(result["rows"][0]))
        table.writeheader()
        table.writerows(result["rows"])
    with (out / "badcases.jsonl").open("x", encoding="utf8") as stream:
        for a in result["scores"]:
            if a["triage"]:
                print(json.dumps(a, ensure_ascii=False), file=stream)
    export(opts.directory, out, result)
    print(json.dumps(result["totals"]))


if __name__ == "__main__":
    main()
