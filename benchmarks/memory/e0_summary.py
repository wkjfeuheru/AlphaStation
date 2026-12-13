"""Reconcile saved E0 evidence offline. Never issue or repair model requests."""

from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from statistics import median
import json
import sqlite3

from ..harness.dataset import digest, write_json
from .dataset import parse, rows, spec
from .e0_cases import CASES, FOLLOWUPS
from .annotation import Label, PRO, REVIEW
from .budget import Ledger
from .e0_corpus import queries, drafts
from .report import jsonlines


def read(path):
    return parse(path.read_text(encoding="utf8"))


def reconcile(root):
    db = root / "campaign.sqlite"
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        if conn.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise ValueError("ledger integrity failure")
        if (
            conn.execute("select token from identity").fetchone()[0]
            != root.with_suffix(".identity").read_text(encoding="utf8").strip()
        ):
            raise ValueError("ledger does not match campaign")
        calls = list(conn.execute("select * from calls"))
    spend = defaultdict(Counter)
    durations = defaultdict(list)
    receipts = {}
    for c in calls:
        if c["state"] != "settled":
            continue
        r = read(root / "receipts" / (c["id"] + ".json"))
        if (
            digest(r) != c["receipt"]
            or r.get("hash", r.get("request_hash")) != c["request"]
        ):
            raise ValueError("invalid receipt")
        receipts[c["id"]] = r
        usage = parse(c["usage"])
        model = c["model"]
        spend[model].update(
            calls=1, inputs=usage["input"], outputs=usage["output"], nano_cny=c["cost"]
        )
        durations[model].append(r["elapsed"])
    for model, stats in spend.items():
        stats["median_seconds"] = round(median(durations[model]), 3)
        stats["cny"] = stats.pop("nano_cny") / 1e9
    totals = Ledger(root, spec()).summary()
    write_json(root / "usage/cost_summary.json", totals)
    return totals, spend, receipts


def rank_coverage(receipts, folder):
    out = []
    for q in queries():
        for model in (PRO, REVIEW):
            ids = sorted(m.memory_id for m in drafts())
            Random(digest([spec().seed, model, q.query_id])).shuffle(ids)
            for start in range(0, len(ids), 20):
                key = ["E0-draft", ["rank", q.query_id, start]]
                r = receipts.get(digest(["pilot", key, model]))
                expected = ids[start : start + 20]
                result = {}
                error = None
                if r:
                    try:
                        if r["finish"] != "stop":
                            raise ValueError("truncated")
                        for item in parse(r["content"])["items"]:
                            value = Label.model_validate(item)
                            if value.id not in expected or value.id in result:
                                raise ValueError("unexpected or duplicate label")
                            result[value.id] = value.model_dump()
                    except (ValueError, TypeError, KeyError) as exc:
                        result.clear()
                        error = type(exc).__name__
                out.append(
                    dict(
                        query_id=q.query_id,
                        model=model,
                        start=start,
                        attempted=bool(r),
                        error=error,
                        labels=result,
                        missing=[k for k in expected if k not in result],
                    )
                )
    jsonlines(folder / "first-attempts.jsonl", out)
    return dict(
        batches=sum(r["attempted"] for r in out),
        partial=sum(bool(r["missing"]) and r["attempted"] for r in out),
        labels=sum(len(r["labels"]) for r in out),
        missing=sum(len(r["missing"]) for r in out if r["attempted"]),
        unattempted=sum(len(r["missing"]) for r in out if not r["attempted"]),
    )


def diagnostics(root):
    from .runtime import Observation
    from .e0_labels import probes

    folder = root / "draft-labels"
    check = Counter()
    for ref, *_ in probes():
        path = folder / (ref + ".json")
        if not path.exists():
            check["not_completed"] += 1
            continue
        doc = read(path)
        if "prelabel" in doc:
            check["paired"] += 1
            check["write_disagreement"] += int(doc["prelabel"]["disagreement"])
        else:
            check["prelabel_" + doc["prelabel_error"]] += 1
        if "judge" in doc:
            v = doc["judge"]
            check["judged"] += 1
            check["secondary"] += int(v["secondary"] is not None)
            check["pending"] += int(v["pending"])
            check[v["primary"]["match"]] += 1
        else:
            check["judge_" + doc["judge_error"]] += 1
    followup = Counter()
    for ref, *_ in probes(followup=True):
        path = folder / (ref + ".json")
        if not path.exists():
            followup["not_completed"] += 1
            continue
        doc = read(path)
        if "judge" not in doc:
            followup["judge_" + doc["judge_error"]] += 1
            continue
        verdict = doc["judge"]
        followup["judged"] += 1
        followup[verdict["primary"]["match"]] += 1
        followup["pending"] += int(verdict["pending"])
        followup["secondary"] += int(verdict["secondary"] is not None)
    result = {}
    for q in queries():
        key = q.query_id
        stats = [read(f)["stats"] for f in folder.glob(key + "-*.json")]
        item = dict(
            processed_batches=len(stats),
            first_missing=sum(s["first_missing"] for s in stats),
            unresolved=sum(len(s["unresolved"]) for s in stats),
        )
        ranked = folder / (key + ".jsonl")
        if ranked.exists():
            answers = list(rows(ranked))
            if len({a["memory_id"] for a in answers}) != len(answers) or any(
                a["query_id"] != key for a in answers
            ):
                raise ValueError("invalid paired ranking")
            item.update(
                paired=len(answers),
                disagreements=sum(a["disagreement"] for a in answers),
                relevant_by_model={
                    model: sum(a[side]["relevance"] >= 2 for a in answers)
                    for model, side in ((PRO, "a"), (REVIEW, "b"))
                },
            )
        path = root / "retrieval" / (key + ".json")
        if path.exists():
            doc = read(path)
            if doc["query"] != q.model_dump(mode="json"):
                raise ValueError("retrieval query changed")
            aliases = read(path.parent / "aliases.json")
            snap = Observation(raw=doc["raw"], rounds=doc["rounds"]).snapshot(
                aliases=aliases
            )
            if any(
                row["id"] not in aliases.values()
                for name in ("r1", "r2", "r3")
                for row in snap[name]
            ):
                raise ValueError("unknown retrieval id")
            item["first_dispatch"] = snap
            if ranked.exists():
                direct = {
                    a["memory_id"]
                    for a in answers
                    if a["a"]["relevance"] == a["b"]["relevance"] == 3
                }
                item["both_direct_r3"] = len(
                    direct.intersection(r["id"] for r in snap["r3"])
                )
        result[key] = item
    return dict(probes=dict(check), judge_v2=dict(followup), queries=result)


def analyze(root):
    costs, spend, receipts = reconcile(root)
    first = rank_coverage(receipts, root / "draft-labels")
    sessions = []
    for key, text in CASES:
        folder = root / "sessions" / key
        if read(folder / "source.json")["question"] != text:
            raise ValueError("input changed")
        events = list(rows(folder / "events.jsonl"))
        archived = list(rows(folder / "archived.jsonl"))
        if archived[: len(events)] != events:
            raise ValueError("archive inconsistent")
        jobs = read(folder / "jobs.json")
        job = next(x for x in jobs if x["kind"] == "distillation")
        candidates = read(folder / "candidates.json")
        event_ids = {e["event_id"] for e in events}
        if any(
            not set(c["content"]["source_event_ids"]) <= event_ids for c in candidates
        ):
            raise ValueError("foreign event reference")
        sessions.append(
            dict(
                case=key,
                terminal=events[-1]["type"],
                events=len(events),
                state=job["status"],
                calls=job["calls"],
                error=job["error"],
                by_origin={
                    origin: dict(
                        Counter(
                            c["status"] for c in candidates if c["origin"] == origin
                        )
                    )
                    for origin in ("intent", "distillation")
                },
            )
        )
    pairs = {}
    for key in FOLLOWUPS:
        arms = {}
        for arm in "ABC":
            r = read(root / "pairs" / (key + "-" + arm + ".json"))
            if r["question"] != FOLLOWUPS[key][0]:
                raise ValueError("paired input mismatch")
            delivered = [x["r3"] for row in r["rounds"] for x in row["dispatches"]]
            arms[arm] = dict(
                first_delivery=delivered[0] if delivered else [],
                plan=r["plan"],
                workspace=r["workspace"],
            )
        if (
            len({s["workspace"] for s in arms.values()}) != 3
            or arms["B"]["workspace"]
            != read(root / "sessions" / key / "source.json")["workspace"]
        ):
            raise ValueError("unexpected paired workspaces")
        pairs[key] = arms
    result = dict(
        costs=costs,
        providers=spend,
        first_attempts=first,
        sessions=sessions,
        pairs=pairs,
        **diagnostics(root),
        diagnostic_only=True,
    )
    write_json(root / "e0-summary.json", result)
    return result


if __name__ == "__main__":
    print(
        json.dumps(
            analyze(Path("var/memory-evaluation/campaign-v1")), ensure_ascii=False
        )
    )
