"""Only read sanitized aggregate fields from the historical live12 ledger."""

import json
from collections import Counter


def records(path):
    with path.open(encoding="utf8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def replay(root):
    events = root / "events.jsonl"
    runs = root / "runs.jsonl"
    report = dict(
        status="missing", TSA=None, AA=None, reason="pre-dispatch trace unavailable"
    )
    if not events.is_file() or not runs.is_file():
        return report
    rows = list(records(runs))
    counts = Counter()
    seen = {}
    for event in records(events):
        key = (event["run_id"], event["seq"])
        if key in seen:
            if seen[key] != event:
                raise ValueError("conflicting event identities")
            continue
        seen[key] = event
        counts[event["type"]] += 1
    groups = {}
    for mode in ("direct", "ptc"):
        subset = [r for r in rows if r["mode"] == mode]
        groups[mode] = [len(subset)] + [
            sum(r[k] for r in subset)
            for k in (
                "success",
                "model_calls",
                "business_calls",
                "tokens",
                "receipt_hits",
            )
        ]
    correct = groups == dict(
        direct=[6, 5, 27, 104, 147902, 0], ptc=[6, 5, 8, 120, 25981, 16]
    )
    correct &= all(
        counts[name] == n
        for name, n in [
            ("model.request", 35),
            ("business.result", 224),
            ("business.reused", 16),
        ]
    )
    correct &= {r["run_id"] for r in rows} == {
        f"T{n}:1:{mode}" for n in range(1, 7) for mode in groups
    }
    report.update(
        observed=dict(counts),
        groups=groups,
        status="matched_totals" if correct else "incomplete",
    )
    return report
