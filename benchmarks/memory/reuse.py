"""Pair new sessions, never reuse a follow-up as a source."""

from random import Random
from .metrics import mean, ratio
from ..harness.dataset import digest


def run_pair(pair, split, prepare, execute, seed):
    for mode in pair.modes:
        snapshot = prepare(pair.source_task_ref, mode)
        for repeat in range(3 if split == "test" else 1):
            arms = list("ABC")
            Random(digest([seed, pair.pair_id, mode, repeat])).shuffle(arms)
            for arm in arms:
                session = digest([pair.pair_id, mode, repeat, arm])
                source = {"A": None, "B": snapshot, "C": pair.oracle_ref}[arm]
                result = execute(pair.followup_task_ref, mode, session, source)
                yield dict(
                    pair_id=pair.pair_id,
                    mode=mode,
                    arm=arm,
                    repeat=repeat,
                    session=session,
                    result=result,
                )


def summarize_pairs(rows):
    index = {}
    for row in rows:
        group = (row["pair_id"], row["mode"], row["repeat"])
        bucket = index.setdefault(group, {})
        if row["arm"] in bucket:
            raise ValueError("duplicate arm")
        bucket[row["arm"]] = row["result"]
    if any(set(v) != set("ABC") for v in index.values()):
        raise ValueError("incomplete paired result")
    summary = {}
    for arm in "ABC":
        results = [v[arm] for v in index.values()]
        summary[arm] = {
            key: mean(r.get(key) for r in results)
            for key in (
                "success",
                "first_pass",
                "recurrence",
                "adherence",
                "misapplication",
                "calls",
                "tools",
                "retries",
                "elapsed",
                "tokens",
                "cost",
            )
        }
        summary[arm]["reuse"] = (
            None
            if arm == "A"
            else mean(
                bool(r["injected"] and r["behavior_evidence"] and r["grade"] >= 2)
                for r in results
                if r.get("eligible")
            )
        )
    for before, after in ("AB", "BC"):
        summary[f"{after}-{before}"] = {
            k: mean(
                v[after][k] - v[before][k]
                for v in index.values()
                if v[after].get(k) is not None and v[before].get(k) is not None
            )
            for k in ("success", "tokens", "elapsed", "recurrence", "first_pass")
        }
    return summary


def funnel(targets):
    if len({x["target_id"] for x in targets}) != len(targets):
        raise ValueError("duplicate target opportunity")
    stages = {}
    for stage in ("extracted", "published", "retrieved", "injected", "used", "benefit"):
        n = len(targets)
        targets = [r for r in targets if r[stage]]
        stages[stage] = dict(n=len(targets), denominator=n, rate=ratio(len(targets), n))
    return stages
