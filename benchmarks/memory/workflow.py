"""Offline result processing and independent human review gates."""

from collections import defaultdict
from datetime import datetime, timezone
from ..harness.dataset import digest, write_json
from .dataset import rows, local, parse, index, validate, TABLES
from .annotation import (
    rank_batches,
    write_labels,
    review_sample,
    import_review,
)
from .judge import Verdict, assess
from .calibration import judge_gate, calibrate, hitl_metrics, scan
from .metrics import (
    score_recall,
    aggregate_recall,
    score_preference,
    score_write,
    aggregate_write,
    mean,
    bootstrap,
)
from .attribution import retrieval_errors, attribute, compare
from .reuse import summarize_pairs, funnel
from .report import jsonlines, render_report, save_review_queue


def read(path):
    return parse(path.read_text(encoding="utf8"))


def load(root, key):
    return list(rows(local(root, key + ".jsonl"), TABLES[key]))


def plan(root, config):
    root.mkdir(parents=True, exist_ok=True)
    (root / "source").mkdir(exist_ok=True)
    result = {
        "config_hash": digest(config.model_dump()),
        "version": config.version,
        "seed": config.seed,
        "counts": {
            "write": 240,
            "recall": 240,
            "reuse": 24,
            "experience": 240,
            "preference": 60,
        },
        "pilot": {
            "agent": 8,
            "extraction": 16,
            "corpus": 12,
            "ranking_queries": 3,
            "judge": 12,
            "pairs": 2,
        },
        "limits": config.caps.model_dump(),
        "audit": {"ordinary": 0.20, "hitl_real": 10, "reviewer": "owner"},
        "required": list(TABLES),
        "status": "PLAN_ONLY",
    }
    dest = root / "plan.json"
    if dest.exists() and read(dest) != result:
        raise ValueError("plan changed")
    write_json(dest, result)
    return result


def queue_item(item, stage, evidence, options):
    return {
        "item_id": item,
        "version": digest(evidence),
        "stage": stage,
        "evidence": evidence,
        "allowed": options,
    }


def annotate(root, conf, provider, *, pilot=False):
    source = root / ("pilot" if pilot else "source")
    target = root / ("pilot-labels" if pilot else "labels")
    memories = load(source, "corpus")
    if len(memories) != 300:
        raise ValueError("requires 300 vetted, redacted source entries")
    queries = [q for q in load(source, "queries") if q.kind == "experience"]
    cases = index(load(source, "cases"), "case_id")
    writes = [c for c in cases.values() if c.task_type == "write"]
    if pilot:
        queries, writes = queries[:3], writes[:16]
    if len(queries) != (3 if pilot else 180) or len(writes) != (16 if pilot else 240):
        raise ValueError("insufficient material")
    samples = []
    for m in memories[:12] if pilot else memories:
        samples.append(
            queue_item(m.memory_id, "corpus", m.model_dump(), ["accept", "correct"])
        )
    ranked = []
    for q in queries:
        for result in rank_batches(
            q, memories, provider.ask, conf.seed, conf.batch_size
        ):
            result.update(
                stratum=cases[q.case_id].scenario,
                high_risk=cases[q.case_id].scenario == "access",
            )
            ranked.append(result)
    for r in review_sample(ranked, fraction=0.20, seed=conf.seed):
        samples.append(queue_item(r["item_id"], "rank", r, ["A", "B", "correct"]))
    gold = []
    for c in writes:
        events = list(rows(local(source, c.input_ref)))
        initial = read(local(source, c.initial_state_ref))
        result = write_labels(c.case_id, events, initial, provider.ask)
        result.update(
            stratum=c.path,
            high_risk=bool(
                set(c.tags) & {"conflict", "update", "access", "complex", "deletion"}
            ),
        )
        gold.append(result)
    # If target boundaries differ a human must resolve the complete case first.
    targets = []
    for item in gold:
        if item["disagreement"]:
            samples.append(
                queue_item(item["item_id"], "write", item, ["A", "B", "correct"])
            )
        else:
            for name in ("targets", "negative_targets"):
                for n, target_gold in enumerate(item["a"][name]):
                    targets.append(
                        dict(
                            item_id=digest([item["item_id"], name, n]),
                            case_id=item["item_id"],
                            target=target_gold,
                            high_risk=item["high_risk"],
                            stratum=item["stratum"],
                            disagreement=False,
                        )
                    )
    for item in review_sample(targets, fraction=0.20, seed=conf.seed):
        samples.append(
            queue_item(item["item_id"], "write", item, ["accept", "correct"])
        )
    target.mkdir(exist_ok=True)
    save_review_queue(target, samples)
    jsonlines(target / "ranking.jsonl", ranked)
    jsonlines(target / "write.jsonl", gold)
    return {
        "rank_pairs": len(ranked),
        "write_cases": len(gold),
        "review": len(samples),
        "pilot": pilot,
    }


def review(root, path, stage):
    target = root / stage
    queue = list(rows(target / "queue.jsonl"))
    accepted = list(import_review(path, queue, {"owner"}))
    history = target / "reviews.jsonl"
    known = {r["item_id"]: r for r in rows(history)} if history.exists() else {}
    for item in accepted:
        old = known.get(item["item_id"])
        if old and any(
            old[k] != item[k] for k in ("version", "verdict", "reason", "reviewer")
        ):
            raise ValueError("review conflict; create new revision")
    with history.open("a", encoding="utf8") as f:
        import json

        for item in accepted:
            if item["item_id"] not in known:
                known[item["item_id"]] = item
                f.write(
                    json.dumps(
                        dict(item, at=datetime.now(timezone.utc).isoformat()),
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    return {"reviewed": len(known), "pending": len(queue) - len(known)}


def check_reviews(root):
    labels = root / "labels"
    queue = list(rows(labels / "queue.jsonl"))
    decisions = {d["item_id"]: d for d in rows(labels / "reviews.jsonl")}
    if not queue or any(
        q["item_id"] not in decisions
        or decisions[q["item_id"]]["version"] != q["version"]
        for q in queue
    ):
        raise ValueError("human reviews outstanding or stale")
    if any(d["verdict"] == "correct" for d in decisions.values()):
        raise ValueError("correct labels and regenerate review queue before freeze")
    # Model suggestions and reviewer arbitration are bound to the actual frozen labels.
    source = root / "source"
    ranks = {(r.query_id, r.memory_id): r for r in load(source, "qrels")}
    choices = list(rows(labels / "ranking.jsonl"))
    if (
        len(choices) != 43200
        or len({(r["query_id"], r["memory_id"]) for r in choices}) != 43200
    ):
        raise ValueError("incomplete dual annotation")

    def chosen(r):
        verdict = decisions.get(r["item_id"], {}).get("verdict")
        if r["disagreement"] and verdict not in ("A", "B"):
            raise ValueError("missing arbitration")
        return r["b" if verdict == "B" else "a"]

    for r in choices:
        label = chosen(r)
        match = ranks[r["query_id"], r["memory_id"]]
        if (match.revision, match.relevance, match.harmful_if_applied) != (
            r["revision"],
            label["relevance"],
            label["harmful_if_applied"],
        ):
            raise ValueError("gold qrel differs from reviewed label")
    writes = index(load(source, "write_gold"), "case_id")
    annotated = list(rows(labels / "write.jsonl"))
    if {r["item_id"] for r in annotated} != set(writes):
        raise ValueError("incomplete write annotation")
    for r in annotated:
        if chosen(r) != writes[r["item_id"]].model_dump():
            raise ValueError("gold differs from reviewed write label")
    return digest(decisions)


def run_calibration(root, conf):
    source = root / "calibration"
    approved = list(rows(source / "judge.jsonl"))
    gate = judge_gate(approved)
    result = {"judge": gate}
    if gate["passed"]:
        records = list(rows(source / "dev.jsonl"))
        expected = read(source / "counts.json")
        for kind in ("preference", "experience"):
            group = [r for r in records if r["kind"] == kind]
            result[kind] = dict(
                calibration=calibrate(group),
                hitl=hitl_metrics(group),
                tuning=scan(group, conf.thresholds, kind=kind, expected=expected[kind]),
            )
    write_json(root / "calibration.json", result)
    return result


def evaluate(root, experiment, conf, *, split, ask=None):
    frozen = root / "frozen" / "v1"
    meta = read(frozen / "manifest.json")
    if validate(frozen)["digest"] != meta["digest"]:
        raise ValueError("frozen dataset changed")
    if split == "test":
        gate = read(root / "calibration.json")
        if not gate["judge"]["passed"]:
            raise ValueError("judge calibration not passed")
    output = root / "experiments" / experiment
    traces = output / "traces"
    cases = index((c for c in load(frozen, "cases") if c.split == split), "case_id")
    corpus = index(load(frozen, "corpus"), "memory_id")
    queries = index(load(frozen, "queries"), "case_id")
    qrels = defaultdict(list)
    for r in load(frozen, "qrels"):
        qrels[r.query_id].append(r)
    gold = index(load(frozen, "write_gold"), "case_id")
    records = list(rows(traces / "observations.jsonl"))
    if not records:
        raise ValueError("empty observations")
    if {r["case_id"] for r in records} - cases.keys():
        raise ValueError("observations outside selected split")
    seen = set()
    metrics = {}
    writes = defaultdict(list)
    retrieval = []
    preferences = []
    queue = []
    errors = []
    verdict_log = []
    scored = []
    for row in records:
        key = row["case_id"]
        case = cases[key]
        arm = row.get("arm", "H1")
        ident = (key, arm, row.get("repeat", 0))
        if ident in seen:
            raise ValueError("duplicate run")
        seen.add(ident)
        if row.get("error"):
            errors.append(dict(attribute(row), status="INFRA_ERROR"))
            continue
        if row.get("repeat", 0):
            continue
        trace = row["trace"]
        if case.task_type == "recall":
            q = queries[key]
            if q.kind == "preference":
                result = score_preference(q, corpus, trace["loaded"], trace["r3"])
                preferences.append(result)
                if result["excluded"] or result["stale"]:
                    errors.append(
                        attribute(
                            dict(case_id=key, safety=True, evidence={"G05": [key]})
                        )
                    )
            else:
                labels = qrels[q.query_id]
                if trace.get("ambiguous"):
                    errors.append(attribute(dict(case_id=key, unresolved=True)))
                    continue
                result = score_recall(labels, trace)
                retrieval.append(dict(result, group_id=case.group_id))
                errors.extend(retrieval_errors(key, labels, trace))
        elif case.task_type == "write":
            verdicts = {}
            unresolved = False
            for item in trace["units"]:
                for target in gold[key].targets:
                    pair = [key, arm, item["id"], target.gold_id]
                    if ask:
                        events = list(rows(local(frozen, case.input_ref)))
                        ev = assess(item["content"], target, events, ask, pair)
                        verdict_log.append(
                            dict(
                                pair=pair,
                                **{
                                    k: v.model_dump() if hasattr(v, "model_dump") else v
                                    for k, v in ev.items()
                                },
                            )
                        )
                        if ev["pending"]:
                            queue.append(
                                queue_item(
                                    digest(pair),
                                    "judge",
                                    verdict_log[-1],
                                    ["A", "B", "correct"],
                                )
                            )
                            unresolved = True
                        value = ev["primary"]
                    else:
                        value = Verdict.model_validate(item["verdicts"][target.gold_id])
                    verdicts[item["id"], target.gold_id] = value
            if unresolved:
                continue
            result = score_write(gold[key], trace["units"], verdicts)
            writes[arm].append(dict(result, group_id=case.group_id))
            if (
                result["valid"] != result["expected"]
                or result["valid"] != result["published"]
                or row.get("safety")
            ):
                errors.append(attribute(row))
        else:
            raise ValueError("use reuse_results.jsonl for paired runs")
        scored.append(dict(case_id=key, arm=arm, result=result))
    if retrieval:
        stats = aggregate_recall(retrieval)
        stats["recall5_interval"] = bootstrap(
            retrieval,
            lambda data: mean(r["r2"]["5"]["recall"] for r in data),
            seed=conf.seed,
        )
        metrics["retrieval"] = stats
    if preferences:
        metrics["preference"] = {
            k: mean(row[k] for row in preferences) for k in preferences[0]
        }
    if writes:
        metrics["write"] = {arm: aggregate_write(data) for arm, data in writes.items()}
        for arm, data in writes.items():
            metrics["write"][arm]["f1_interval"] = bootstrap(
                data, lambda batch: aggregate_write(batch)["f1"], seed=conf.seed
            )
    if (traces / "reuse_results.jsonl").exists():
        metrics["reuse"] = summarize_pairs(list(rows(traces / "reuse_results.jsonl")))
    if (traces / "funnel.jsonl").exists():
        metrics.setdefault("reuse", {})["funnel"] = funnel(
            list(rows(traces / "funnel.jsonl"))
        )
    manifest = {
        "version": experiment,
        "scope": split,
        "dataset": meta["digest"],
        "config": digest(conf.model_dump()),
        "observed": len(records),
        "scored": len(scored),
        "cases_expected": len(cases),
        "first_round_only": True,
    }
    jsonlines(output / "scores.jsonl", scored)
    jsonlines(output / "judge/judgments.jsonl", verdict_log)
    return render_report(output, metrics, errors, manifest, queue)


def compare_runs(before, after):
    a, b = [read(p / "manifest.json") for p in (before, after)]
    if any(a[k] != b[k] for k in ("dataset", "scope")):
        raise ValueError("incompatible comparison")
    diff = compare(*(list(rows(p / "badcases/cases.jsonl")) for p in (before, after)))
    write_json(after / "comparison/baseline_diff.json", diff)
    return diff
