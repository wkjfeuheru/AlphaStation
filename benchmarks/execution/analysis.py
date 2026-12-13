"""Separate scripted checks from future baseline comparisons."""

import json
from collections import Counter

from .dataset import write
from .scoring import aggregate


def compare_versions(before, after):
    keys = sorted(set(before) | set(after))
    grouped = {k: [] for k in ("fixed", "regressed", "passed", "failed", "unpaired")}
    for key in keys:
        state = {
            ("fail", "pass"): "fixed",
            ("pass", "fail"): "regressed",
            ("pass", "pass"): "passed",
            ("fail", "fail"): "failed",
        }.get((before.get(key), after.get(key)), "unpaired")
        grouped[state].append(key)
    for name, part, other in [
        ("fix_rate", "fixed", "failed"),
        ("regression_rate", "regressed", "passed"),
    ]:
        total = len(grouped[part]) + len(grouped[other])
        grouped[name] = len(grouped[part]) / total if total else None
    return grouped


def summarize_events(events):
    queries = [r for r in events if r.get("targets") and "results" in r]
    routes = [
        r
        for r in events
        if r.get("eligible") and r.get("recommended") in ("ptc", "direct")
    ]
    ptc = sum(r["path"] == "ptc" for r in routes)
    recommended = sum(r["recommended"] == "ptc" for r in routes)
    tp = sum(r["path"] == r["recommended"] == "ptc" for r in routes)
    metrics = {
        f"hit{k}": [
            sum(bool(set(r["results"][:k]) & set(r["targets"])) for r in queries),
            len(queries),
        ]
        for k in (1, 3, 5)
    }
    metrics.update(
        ptc_precision=[tp, ptc],
        ptc_recall=[tp, recommended],
        routing_accuracy=[
            sum(r["path"] == r["recommended"] for r in routes),
            len(routes),
        ],
    )
    return metrics


def report(rows, *, baseline=False):
    if baseline and any(r.get("synthetic", True) for r in rows):
        raise ValueError("synthetic records cannot enter a baseline")
    return aggregate(rows)


def save_controls(out, results, negatives):
    checks = report(results)
    rejects = [r for r in negatives if r["verdict"] == "fail"]
    write(
        out / "metrics.json",
        dict(baseline_eligible=False, scripted=checks, rejected_controls=len(rejects)),
    )
    incidents = []
    for label, group in [("negative", negatives), ("positive", results)]:
        for row in group:
            if not row["failures"] and not row["issues"]:
                continue
            incidents.append(
                dict(
                    case_id=row["id"],
                    variant=label,
                    failures=row["failures"],
                    issues=row["issues"],
                    synthetic=True,
                    status="test_control",
                )
            )
    with (out / "badcases.jsonl").open("x", encoding="utf8") as stream:
        for item in incidents:
            print(json.dumps(item, ensure_ascii=False), file=stream)
    counts = Counter(code for r in incidents for code in r["failures"])
    directory = out / "reports"
    directory.mkdir()

    def md(name, lines):
        (directory / f"{name}.md").write_text(
            "# P0 合成测试，禁止作为 Agent 成绩\n\n" + "\n".join(lines) + "\n",
            encoding="utf8",
        )

    md(
        "summary",
        [
            f"- 通过正例 {checks['TSR']['numerator']}/{len(results)}",
            f"- 拦截反例 {len(rejects)}/{len(negatives)}",
        ],
    )
    md("capability", [f"- {r['id']} {r['verdict']}" for r in results])
    md("attribution", [f"- {code} 触发 {n} 次" for code, n in sorted(counts.items())])
    md("efficiency", ["脚本未调用模型，不能推断模型 Token 或端到端延迟。"])
    md("comparison", ["尚无可比的正式基线。"])
