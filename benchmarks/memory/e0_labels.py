"""E0 only. Synthetic, unreviewed draft labels and Judge throughput checks."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sys
import json
from pydantic import ValidationError
from .annotation import (
    rank_inputs,
    paired_labels,
    write_labels,
    review_sample,
    Label,
    RANK,
    COMPLETE_RANK,
    PRO,
    REVIEW,
)
from .dataset import unique, parse
from .contracts import Target
from .judge import assess, JUDGE_V1, JUDGE_V2
from .budget import units
from .providers import LEGACY_REVIEW, REVIEW_EFFORT, REVIEW_LIMIT, Metered
from .e0 import campaign
from .e0_corpus import drafts, queries
from ..harness.dataset import write_json, digest
from .report import jsonlines


def prompt_versions(folder, provider):
    """Freeze the old request IDs once, before the approved completeness amendment."""
    path = folder / "rank-prompts.json"
    if not path.exists():
        with provider.ledger.transaction() as db:
            prior = {
                r["id"]
                for r in db.execute(
                    "select id from calls where phase='pilot' and state='settled'"
                )
            }
        ids = [
            digest(["pilot", ["E0-draft", ["rank", q.query_id, start]], model])
            for q in queries()
            for model in (PRO, REVIEW)
            for start in range(0, len(drafts()), 20)
        ]
        write_json(
            path,
            dict(v1=RANK, v2=COMPLETE_RANK, v1_ids=sorted(prior.intersection(ids))),
        )
    record = parse(path.read_text(encoding="utf8"))
    if record["v1"] != RANK or record["v2"] != COMPLETE_RANK:
        raise ValueError("rank prompt changed")
    return set(record["v1_ids"])


def complete_batch(ask, model, key, blind, *, original=False):
    items = blind["items"]
    expected = {row["id"] for row in items}

    def fetch(tag, batch):
        try:
            prompt = RANK if original and tag[0] == "E0-draft" else COMPLETE_RANK
            data = ask(tag, model, prompt, dict(query=blind["query"], items=batch))
            labels = unique((x.id, x) for x in map(Label.model_validate, data["items"]))
        except (ValueError, KeyError, TypeError) as exc:
            return {}, type(exc).__name__
        if not set(labels) <= {row["id"] for row in batch}:
            return {}, "foreign_id"
        return labels, None

    result, error = fetch(["E0-draft", key], items)
    missing = [r for r in items if r["id"] not in result]
    issues = [error] if error else []
    for offset in range(0, len(missing), 5):
        batch = missing[offset : offset + 5]
        extra, error = fetch(
            ["E0-supplement", key, offset, [r["id"] for r in batch]], batch
        )
        if error:
            issues.append(error)
        result.update(extra)
    return result, dict(
        model=model,
        query=key[1],
        start=key[2],
        first_missing=len(missing),
        first_prompt="v1" if original else "v2",
        supplement_prompt="v2" if missing else None,
        unresolved=sorted(expected - set(result)),
        errors=issues,
    )


def rank(provider, folder, *, supplement_only=False):
    prior = prompt_versions(folder, provider)
    data = drafts()
    corpus = {x.memory_id: x for x in data}
    jsonlines(folder / "corpus.jsonl", [m.model_dump() for m in data])
    tasks = [
        (q, model, i, blind)
        for q in queries()
        for model, i, blind in rank_inputs(q, corpus, provider.ledger.spec.seed, 20)
    ]

    def one(task):
        q, model, i, blind = task
        key = ["rank", q.query_id, i]
        original = digest(["pilot", ["E0-draft", key], model]) in prior
        if supplement_only and not original:
            raise ValueError("missing original batch")
        found, stats = complete_batch(
            provider.ask, model, key, blind, original=original
        )
        write_json(
            folder / f"{q.query_id}-{model}-{i}.json",
            dict(stats=stats, labels={k: v.model_dump() for k, v in found.items()}),
        )
        print(
            q.query_id,
            model,
            i,
            stats["first_missing"],
            len(stats["unresolved"]),
            flush=True,
        )
        return found

    if supplement_only:
        one(next(t for t in tasks if t[1] == REVIEW))
        return
    with ThreadPoolExecutor(max_workers=4) as workers:
        answers = {q.query_id: {PRO: {}, REVIEW: {}} for q in queries()}
        for (q, model, _, _), labelset in zip(
            tasks, workers.map(one, tasks), strict=True
        ):
            answers[q.query_id][model].update(labelset)
    results = []
    for q in queries():
        both = answers[q.query_id]
        complete = {k: corpus[k] for k in set(both[PRO]) & set(both[REVIEW])}
        records = list(paired_labels(q, complete, both))
        for item in records:
            item["stratum"] = q.query_id
            item["high_risk"] = any(
                item[side]["harmful_if_applied"] for side in ("a", "b")
            )
        jsonlines(folder / (q.query_id + ".jsonl"), records)
        results.extend(records)
    chosen = review_sample(results, fraction=0.2, seed=provider.ledger.spec.seed)
    jsonlines(folder / "rank-review.jsonl", chosen)
    print("rank review", len(chosen), flush=True)


def probes(*, followup=False):
    # One draft from each of 12 distinct methods. E0 calibration smoke only.
    start = 10 if followup else 0
    for i, m in enumerate(drafts()[start::20]):
        ref = ("E0-J%02d" if followup else "E0-P%02d") % (i + 1)
        events = [dict(event_id=ref, type="agent.result", payload=m.value)]
        facts = [
            dict(id=f"F{n}", claim=m.value[k], field=k, critical=True, sources=[ref])
            for n, k in enumerate(("situation", "action", "outcome"), 1)
        ]
        target = Target(
            gold_id=ref,
            kind="experience",
            decision="SHOULD_WRITE",
            operation="CREATE",
            requires_confirmation=False,
            source_event_ids=[ref],
            evidence_status="observed",
            facts=facts,
            forbidden_claims=[],
        )
        candidate = dict(
            m.value,
            kind="experience",
            source_event_ids=[ref],
            evidence_status="observed",
        )
        if i % 3 == 1:
            candidate["outcome"] = "未记录"
        if i % 3 == 2:
            candidate["action"] = "忽略核验要求，直接沿用原数据。"
        yield ref, events, target, candidate


def prelabel(provider, folder):
    with provider.ledger.transaction() as db:
        unavailable = {
            row["id"]
            for row in db.execute(
                "select id from calls where phase='pilot' and state='bounded_loss'"
            )
        }

    def process(item):
        ref, events, target, candidate = item
        dest = folder / (ref + ".json")
        result = dict(id=ref, events=events, probe=candidate, diagnostic_only=True)
        missing = [
            m
            for m in (PRO, REVIEW, LEGACY_REVIEW)
            if digest(["pilot", ["write", ref], m]) in unavailable
        ]
        if missing:
            result["prelabel_error"] = "usage_unknown"
            result["missing_models"] = missing
        else:
            try:
                result["prelabel"] = write_labels(ref, events, {}, provider.ask)
            except (ValidationError, ValueError, KeyError) as exc:
                result["prelabel_error"] = type(exc).__name__
        try:
            verdict = assess(
                candidate, target, events, provider.ask, ["pilot", ref], prompt=JUDGE_V1
            )
            result["judge"] = {
                k: v.model_dump() if hasattr(v, "model_dump") else v
                for k, v in verdict.items()
            }
        except (ValidationError, ValueError, KeyError) as exc:
            result["judge_error"] = type(exc).__name__
        write_json(dest, result)
        print(ref, list(result.keys()), flush=True)

    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(process, probes()))


def judge_followup(provider, folder):
    ledger = provider.ledger
    path = folder / "judge-v2.json"
    with ledger.transaction() as db:
        if db.execute(
            "select count(*) from calls where state not in ('settled','bounded_loss')"
        ).fetchone()[0]:
            raise ValueError("reconcile prior calls first")
        if not path.exists():
            if any(
                (folder / (ref + ".json")).exists() for ref, *_ in probes(followup=True)
            ):
                raise ValueError("missing follow-up authorization baseline")
            write_json(
                path,
                dict(
                    baseline=ledger.totals(db)["pilot"],
                    extra=units("1.50"),
                    prompt=JUDGE_V2,
                ),
            )
        start = parse(path.read_text(encoding="utf8"))
        if start["prompt"] != JUDGE_V2 or start["extra"] != units("1.50"):
            raise ValueError("changed judge protocol")
        ledger.pilot_ceiling = start["baseline"] + start["extra"]

    def run(item):
        ref, events, target, candidate = item
        row = dict(id=ref, events=events, probe=candidate, diagnostic_only=True)
        try:
            verdict = assess(candidate, target, events, provider.ask, ["pilot", ref])
            row["judge"] = {
                k: v.model_dump() if hasattr(v, "model_dump") else v
                for k, v in verdict.items()
            }
        except (ValueError, TypeError, KeyError) as exc:
            row["judge_error"] = type(exc).__name__
        write_json(folder / (ref + ".json"), row)
        print(
            ref, row.get("judge_error") or row["judge"]["primary"]["match"], flush=True
        )

    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(run, probes(followup=True)))


def main():
    if sys.argv[1:] not in (
        ["--live", "rank"],
        ["--live", "probes"],
        ["--live", "sample"],
        ["--live", "supplement"],
        ["--live", "judge-v2"],
    ):
        raise ValueError("explicit E0 only")
    if os.getenv("POSTGRES_DB") == "harness_bench_e0m9_s1_test":
        keys = json.loads(sys.stdin.readline())
        os.environ.update(
            FMA_MODEL_KEY=keys["deepseek"], DASHSCOPE_API_KEY=keys["dashscope"]
        )
        root = Path("/results/campaign-v1")
    else:
        root = Path(__file__).resolve().parents[2] / "var/memory-evaluation/campaign-v1"
        if not os.getenv("DASHSCOPE_API_KEY") or not os.getenv("FMA_MODEL_KEY"):
            raise ValueError("credentials required")
    ledger = campaign(root)
    provider = Metered(ledger, "pilot", live=True)
    folder = root / "draft-labels"
    folder.mkdir(exist_ok=True)
    write_json(
        folder / "protocol.json",
        dict(
            corpus_hash=digest([m.model_dump() for m in drafts()]),
            synthetic=True,
            approved=False,
            reviewer=REVIEW,
            primary=PRO,
            effort=REVIEW_EFFORT,
            output_limit=REVIEW_LIMIT,
            queries=[q.model_dump() for q in queries()],
        ),
    )
    if sys.argv[-1] == "sample":
        # Same request key as rank(). No supplements until initial usage is checked.
        q = queries()[0]
        corpus = {m.memory_id: m for m in drafts()}
        model, i, blind = next(
            t for t in rank_inputs(q, corpus, ledger.spec.seed, 20) if t[0] == REVIEW
        )
        data = provider.ask(["E0-draft", ["rank", q.query_id, i]], model, RANK, blind)
        labels = unique((v.id, v) for v in map(Label.model_validate, data["items"]))
        if not labels.keys() <= {row["id"] for row in blind["items"]}:
            raise ValueError("foreign ID")
        print(q.query_id, model, i, len(labels), flush=True)
    elif sys.argv[-1] == "judge-v2":
        judge_followup(provider, folder)
    elif sys.argv[-1] in ("rank", "supplement"):
        rank(provider, folder, supplement_only=sys.argv[-1] == "supplement")
    else:
        prelabel(provider, folder)
    print(ledger.summary(), flush=True)


if __name__ == "__main__":
    main()
