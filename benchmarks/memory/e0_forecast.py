"""Offline E0 extrapolation for the original SPEC workload, no grading or API calls."""

from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
import sqlite3

from ..harness.dataset import digest, write_json
from .dataset import rows
from .e0_summary import analyze, read
from .e0_labels import PRO, REVIEW, probes


def forecast(root):
    summary = analyze(root)
    folder = root / "draft-labels"
    with sqlite3.connect(
        (root / "campaign.sqlite").resolve().as_uri() + "?mode=ro", uri=True
    ) as db:
        calls = dict(db.execute("select id,cost from calls where state='settled'"))
        if db.execute(
            "select count(*) from calls where state not in ('settled','bounded_loss')"
        ).fetchone()[0]:
            raise ValueError("unfinished billing")
    count = defaultdict(Counter)
    times = defaultdict(list)

    def record(group, model, key):
        ident = digest(["pilot", key, model])
        row = read(root / "receipts" / (ident + ".json"))
        k = group + "/" + model
        times[k].append(row["elapsed"])
        usage = row["usage"]
        count[k].update(
            calls=1,
            input=usage["prompt_tokens"],
            output=usage["completion_tokens"],
            nano=calls[ident],
        )

    for batch in rows(folder / "first-attempts.jsonl"):
        q, model, i = batch["query_id"], batch["model"], batch["start"]
        key = ["rank", q, i]
        data = read(folder / f"{q}-{model}-{i}.json")
        stats = data["stats"]
        missing = batch["missing"]
        if len(missing) != stats["first_missing"] or any(
            data["labels"].get(k) != v for k, v in batch["labels"].items()
        ):
            raise ValueError("original labels changed")
        version = stats["first_prompt"]
        record("rank-" + version, model, ["E0-draft", key])
        for j in range(0, len(missing), 5):
            record(
                "supplement-" + version,
                model,
                ["E0-supplement", key, j, missing[j : j + 5]],
            )
    for followup in (False, True):
        for ref, *_ in probes(followup=followup):
            doc = read(folder / (ref + ".json"))
            for model in (PRO, REVIEW):
                if not followup and (model == PRO or "prelabel" in doc):
                    record("write", model, ["write", ref])
                if model == PRO or doc["judge"]["secondary"] is not None:
                    record(
                        "judge-v2" if followup else "judge-v1",
                        model,
                        ["judge", ["pilot", ref]],
                    )
    stats = {}
    for key, v in count.items():
        stats[key] = dict(
            calls=v["calls"],
            inputs=v["input"],
            outputs=v["output"],
            cny=v["nano"] / 1e9,
            median_seconds=round(median(times[key]), 3),
        )

    def avg(group, model):
        n = count[group + "/" + model]
        extra = count.get("supplement-v2/" + model, {}) if group == "rank-v2" else {}
        return (n["nano"] + extra.get("nano", 0)) / 1e9 / n["calls"]

    estimates = {}
    for name, scale in (("configured", 1), ("deepseek_half_price_scenario", 0.5)):
        costs = {
            "rank": 2160 * (scale * avg("rank-v2", PRO) + avg("rank-v2", REVIEW)),
            "write": 540 * (scale * avg("write", PRO) + avg("write", REVIEW)),
            "judge": 780 * scale * avg("judge-v2", PRO) + 195 * avg("judge-v2", REVIEW),
            "agent": 16.03 * scale,
            "generation": 6.26 * scale,
            "vectors": 0.50,
            "pilot": summary["costs"]["pilot"],
        }
        estimates[name] = dict(
            components=costs,
            total=sum(costs.values()),
            above_cap=sum(costs.values()) - 200,
        )
    return dict(diagnostic_only=True, measured=stats, scenarios=estimates)


if __name__ == "__main__":
    root = Path("var/memory-evaluation/campaign-v1")
    result = forecast(root)
    write_json(root / "usage/e0-forecast.json", result)
    print(result["scenarios"])
