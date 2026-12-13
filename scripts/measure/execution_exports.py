"""Local-only artifacts for an independent P1 review."""

import json
from collections import Counter


def link_budget(tasks, runs, entries):
    """Input is a chronological export of the dedicated database, one plan per task."""
    result = []
    for t, r, e in zip(tasks, runs, entries, strict=True):
        amounts = [u["input_tokens"] + u["output_tokens"] for u in r["usage"]]
        if (
            r["id"] != t["id"]
            or e.get("case_id", t["id"]) != t["id"]
            or t["limits"][2] != e["cap"]
            or e["tokens"] != sum(amounts)
            or amounts != [q["settled"] for q in e["requests"]]
            or any(q["status"] != "settled" for q in e["requests"])
        ):
            raise ValueError("unreconciled SQL ledger")
        result.append(dict(e, case_id=t["id"]))
    return result


def write_lines(path, records):
    with path.open("x", encoding="utf8") as stream:
        for record in records:
            print(json.dumps(record, ensure_ascii=False, allow_nan=False), file=stream)


def fraction(group, metric):
    data = group.get(metric, {})
    if not data.get("denominator"):
        return "N/A"
    a, b = data["numerator"], data["denominator"]
    return f"{a}/{b} ({a / b:.1%})"


def timing_table(records):
    if not records:
        return []
    lines = [
        "",
        "## 分段计时（毫秒）",
        "",
        "从 Runner 入口开始计时。首个模型请求前包含初始化和预算预留，部分阶段重叠，请勿相加。沙箱统计含失败尝试。",
        "",
        "| 题号 | 初始化 | 首次模型请求前 | 检查点读 | 检查点写 | 预算预留 | 预算结算 | 沙箱提交 | 沙箱等待 | 沙箱清理 | 收尾 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in records:
        timing = row["timing"]
        first = next(
            (s["start_ms"] for s in timing["spans"] if s["stage"] == "model"), "—"
        )
        totals = timing["totals_ms"]
        sandbox = timing.get("sandbox_ms", {})
        values = [
            row["case_id"],
            timing.get("initialization_ms", "—"),
            first,
            *(
                totals.get(k, "—")
                for k in (
                    "checkpoint_load",
                    "checkpoint_commit",
                    "budget_reserve",
                    "budget_settle",
                )
            ),
            *(sandbox.get(k, "—") for k in ("submit", "wait", "cleanup")),
            totals.get("shutdown", "—"),
        ]
        lines.append("| " + " | ".join(map(str, values)) + " |")
    return lines


def export(root, out, result):
    trace = out / "traces"
    review = out / "evaluation"
    reports = out / "reports"
    for folder in (trace, review, reports):
        folder.mkdir()
    rows = result["rows"]
    scores = result["scores"]
    events = []
    calls = []
    faults = []
    notes = []
    timings = []
    for row in rows:
        key = row["id"]
        run = json.loads((root / (key + ".json")).read_text("utf8"))
        if "timing" in run:
            timings.append(dict(case_id=key, timing=run["timing"]))
        if run.get("delivery_notes"):
            notes.append(dict(case_id=key, notes=run["delivery_notes"]))
        # Keep each stream's original index. Cross-stream chronological order isn't observed.
        for source in (
            "usage",
            "decisions",
            "feedback",
            "sandbox",
            "file_events",
            "answers",
            "diagnostics",
            "budget_events",
        ):
            for idx, data in enumerate(run.get(source, [])):
                events.append(dict(case_id=key, source=source, index=idx, data=data))
        calls.extend(dict(case_id=key, **c) for c in run["business"])
        faults.extend(
            dict(case_id=key, observed=row["observed"], **f) for f in run["faults"]
        )
    write_lines(trace / "events.jsonl", events)
    if timings:
        write_lines(trace / "timings.jsonl", timings)
    if notes:
        write_lines(review / "delivery_notes.jsonl", notes)
    write_lines(trace / "tool_calls.jsonl", calls)
    write_lines(trace / "faults.jsonl", faults)
    write_lines(review / "rule_results.jsonl", result["rule_results"])
    write_lines(
        review / "judge_results.jsonl",
        (
            dict(case_id=r["id"], verdict=r["judge"], tokens=r["judge_tokens"])
            for r in rows
            if r["judge"]
        ),
    )
    write_lines(
        review / "human_reviews.jsonl",
        (dict(case_id=r["id"], verdict=r["human"]) for r in rows if r["human"]),
    )
    write_lines(review / "provisional_scores.jsonl", scores)
    groups = result["groups"]

    def md(name, title, body):
        (reports / (name + ".md")).write_text(
            "# "
            + title
            + "\n\nP1 独立合成试评，禁止纳入正式基线。\n\n"
            + "\n".join(body)
            + "\n",
            encoding="utf8",
        )

    metrics = ("TSR", "TSA", "AA", "DCR", "FRR")
    md(
        "summary",
        "自动初评",
        [f"- {k} {fraction(groups['all'], k)}" for k in metrics]
        + [
            f"- 人工复核记录 {result['totals']['human_reviews']}/{len(rows)}",
            "- 未决题 " + (", ".join(result["totals"]["unresolved"]) or "无"),
        ],
    )
    md(
        "capability",
        "分组指标",
        ["| 组别 | TSR | TSA | AA | DCR | FRR |", "|---|---|---|---|---|---|"]
        + [
            "| " + key + " | " + " | ".join(fraction(g, k) for k in metrics) + " |"
            for key, g in groups.items()
        ],
    )
    counts = Counter(
        rule for s in scores if s["triage"] for rule in s["triage"]["rules"]
    )
    md(
        "attribution",
        "问题线索",
        ["同一题可触发多条规则。以下为待核查信号，根因需结合原始记录确认。", ""]
        + [f"- {k} 涉及 {n} 题" for k, n in sorted(counts.items())]
        + [
            f"- {s['id']} {', '.join(s['triage']['rules'])}，优先级 {s['triage']['priority']}"
            for s in scores
            if s["triage"]
        ],
    )
    md(
        "efficiency",
        "执行效率",
        [
            "含失败题。耗时单位为毫秒。",
            "",
            "| 题号 | 请求 | Token | 执行 | 含初始化与清理 | 模型 | JS | 复用 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        + [
            "| "
            + " | ".join(
                str(r[k])
                for k in (
                    "id",
                    "requests",
                    "tokens",
                    "elapsed_ms",
                    "wall_ms",
                    "model_ms",
                    "sandbox_ms",
                    "reused",
                )
            )
            + " |"
            for r in rows
        ]
        + timing_table(timings),
    )
    index = {r["id"]: r for r in rows}
    comparison = [
        "无可配对的正式版本。仅列故障题相对基础题的观测差值，两者终态和执行路径可能不同。",
        "",
    ]
    for r in rows:
        if r["base"]:
            b = index[r["base"]]
            comparison.append(
                f"- {r['id']} ({r['verdict']}) 相对 {b['id']} ({b['verdict']})，Token {r['tokens'] - b['tokens']:+}，执行耗时 {r['elapsed_ms'] - b['elapsed_ms']:+} 毫秒。"
            )
    md("comparison", "配对观察", comparison)
