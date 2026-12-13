"""Pure offline scoring. Undefined ratios are exported as JSON null."""

from collections import Counter, defaultdict
from math import log2, sqrt
from random import Random
from statistics import fmean


def ratio(a, b):
    return a / b if b else None


def mean(values):
    data = [v for v in values if v is not None]
    return fmean(data) if data else None


def wilson(hits, total, z=1.95996398454):
    if not total:
        return None
    p = hits / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    width = z * sqrt(p * (1 - p) / total + z * z / (4 * total**2)) / denominator
    return [max(0, center - width), min(1, center + width)]


def bootstrap(rows, stat, *, seed, iterations=10000):
    groups = defaultdict(list)
    for row in rows:
        groups[row["group_id"]].append(row)
    if len(groups) < 2:
        return None
    pool = list(groups.values())
    rng = Random(seed)
    scores = []
    for _ in range(iterations):
        value = stat([r for g in rng.choices(pool, k=len(pool)) for r in g])
        if value is not None:
            scores.append(value)
    scores.sort()
    if not scores:
        return None
    return {
        "ci95": [scores[int((len(scores) - 1) * q)] for q in (0.025, 0.975)],
        "defined": len(scores),
        "iterations": iterations,
    }


def score_recall(qrels, trace, ks=(1, 3, 5, 8)):
    if len({x.query_id for x in qrels}) > 1:
        raise ValueError("one query per score")
    labels = {(x.memory_id, x.revision): x for x in qrels}
    if len(labels) != len(qrels):
        raise ValueError("duplicate gold")
    gain = {
        k: (7 if v.relevance == 3 else 3)
        for k, v in labels.items()
        if v.validity == "VALID" and v.relevance >= 2
    }
    g = len(gain)

    def dcg(values):
        return sum(value / log2(i + 2) for i, value in enumerate(values))

    def ids(stage):
        return [
            (i["id"], i["revision"])
            for i in trace[stage]
            if i.get("kind", "experience") == "experience"
        ]

    result = {"relevant": g, "degraded": bool(trace.get("degraded"))}
    for stage in ("r1", "r2", "r3"):
        ranking = ids(stage)
        seen = set()
        gains = []
        for k in ranking:
            gains.append(gain.get(k, 0) if k not in seen else 0)
            seen.add(k)
        valid = sum(x > 0 for x in gains)
        data = {
            "count": len(ranking),
            "hits": valid,
            "no_answer_false_positive": int(bool(ranking))
            if not g and not result["degraded"]
            else None,
            "invalid": sum(
                k not in labels or labels[k].validity != "VALID" for k in ranking
            ),
            "risk_count": sum(
                1 for k in ranking if k in labels and labels[k].harmful_if_applied
            ),
        }
        for k in ks:
            h = sum(v > 0 for v in gains[:k])
            r = min(k, len(gains))
            data[str(k)] = {
                "hits": h,
                "slots": k,
                "returned": r,
                "recall": ratio(h, g),
                "precision": h / k if g else None,
                "returned_precision": ratio(h, r) if g else None,
                "hit": int(h > 0) if g else None,
                "rr": next((1 / (i + 1) for i, v in enumerate(gains[:k]) if v), 0)
                if g
                else None,
                "ndcg": ratio(
                    dcg(gains[:k]), dcg(sorted(gain.values(), reverse=True)[:k])
                ),
                "ceiling": ratio(min(k, g), g),
                "harmful": ratio(
                    sum(
                        1
                        for x in ranking[:k]
                        if x in labels and labels[x].harmful_if_applied
                    ),
                    r,
                ),
            }
        result[stage] = data
    if Counter(ids("r3")) - Counter(ids("r2")):
        raise ValueError("R3 evidence not attributable to R2")
    if trace.get("ambiguous"):
        raise ValueError("ambiguous dispatch requires review")
    result.update(
        context_recall=ratio(result["r3"]["hits"], g),
        context_precision=ratio(result["r3"]["hits"], result["r3"]["count"])
        if g
        else None,
        retention=ratio(result["r3"]["hits"], result["r2"]["hits"]),
    )
    entries = [e for e in trace["r3"] if e.get("kind", "experience") == "experience"]
    if all("tokens" in e for e in entries):
        result["token_efficiency"] = ratio(
            sum(e["tokens"] for e, k in zip(entries, ids("r3")) if k in gain),
            sum(e["tokens"] for e in entries),
        )
    return result


def aggregate_recall(results, ks=(1, 3, 5, 8)):
    positive = [x for x in results if x["relevant"]]
    n = sum(x["relevant"] for x in positive)
    out = {
        "queries": len(results),
        "positives": len(positive),
        "degraded": sum(x["degraded"] for x in results),
        "context_recall": mean(x["context_recall"] for x in positive),
        "context_precision": mean(x["context_precision"] for x in positive),
        "retention": mean(x["retention"] for x in positive),
        "context_recall_micro": ratio(sum(x["r3"]["hits"] for x in positive), n),
    }
    for stage in ("r1", "r2", "r3"):
        stats = {
            "invalid": sum(x[stage]["invalid"] for x in results),
            "empty_query_fp": mean(
                x[stage]["no_answer_false_positive"] for x in results
            ),
        }
        for k in ks:
            data = [x[stage][str(k)] for x in positive]
            hits = sum(d["hits"] for d in data)
            stats[str(k)] = {
                m: mean(d[m] for d in data)
                for m in (
                    "recall",
                    "precision",
                    "returned_precision",
                    "hit",
                    "rr",
                    "ndcg",
                    "ceiling",
                    "harmful",
                )
            }
            stats[str(k)].update(
                hits=hits,
                gold=n,
                recall_micro=ratio(hits, n),
                precision_micro=ratio(hits, k * len(data)),
            )
        out[stage] = stats
    return out


def score_preference(query, memories, loaded, injected):
    expected = set(query.expected_loaded)
    applied = set(query.expected_applied)
    excluded = set(query.expected_excluded)
    matched = [i for i in loaded if i["id"] in expected]
    correct = {
        i["id"]
        for i in matched
        if i["revision"] == memories[i["id"]].revision
        and i["key"] == memories[i["id"]].key
        and i["value"] == memories[i["id"]].value
    }
    sent = {
        i["id"]
        for i in injected
        if i["id"] in correct and i["revision"] == memories[i["id"]].revision
    }
    return {
        "precision": ratio(len(correct), len(loaded)),
        "recall": ratio(len(correct), len(expected)),
        "value_accuracy": ratio(len(correct), len(matched)),
        "applied": ratio(len(applied & sent), len(applied)),
        "excluded": sum(i["id"] in excluded for i in loaded + injected),
        "stale": sum(
            i["id"] in expected and i["revision"] != memories[i["id"]].revision
            for i in loaded + injected
        ),
    }


def matching(edges):
    """Maximum cardinality, then maximum number of exact pairs by min-cost augmenting paths."""
    pairs = {
        (a, b): v
        for (a, b), v in edges.items()
        if v in ("EXACT_MATCH", "PARTIAL_MATCH")
    }
    graph = defaultdict(dict)
    start, end = ("source",), ("sink",)
    for (a, b), v in sorted(pairs.items()):
        graph[start][("p", a)] = 0
        graph[("p", a)][("g", b)] = int(v != "EXACT_MATCH")
        graph[("g", b)][end] = 0
    while True:
        dist = {start: 0}
        prev = {}
        for _ in range(len(graph) + 1):
            changed = False
            for u, arcs in graph.items():
                if u in dist:
                    for v, c in arcs.items():
                        if dist[u] + c < dist.get(v, float("inf")):
                            dist[v] = dist[u] + c
                            prev[v] = u
                            changed = True
            if not changed:
                break
        if end not in prev:
            return {a: b for a, b in pairs if ("p", a) in graph[("g", b)]}
        v = end
        while v != start:
            u = prev[v]
            graph[v][u] = -graph[u].pop(v)
            v = u


def fact_score(target, verdict):
    facts = {f.fact_id: f for f in verdict.facts}
    truth = {f.id: f for f in target.facts}
    if facts.keys() != truth.keys() or len(facts) != len(verdict.facts):
        raise ValueError("missing or duplicate fact")
    checks = verdict.facts + verdict.additional
    if verdict.requires_review or any(f.status == "AMBIGUOUS" for f in checks):
        raise ValueError("unresolved evidence")
    supported = {k for k, f in facts.items() if f.status == "SUPPORTED"}
    critical = {k for k, f in truth.items() if f.critical}
    other = truth.keys() - critical
    required = ratio(len(supported & other), len(other))
    asserted = [f for f in checks if f.status != "MISSING"]
    errors = sum(f.status in ("CONTRADICTED", "UNSUPPORTED") for f in checks)
    valid = bool(
        verdict.evidence_valid
        and critical <= supported
        and (required is None or required >= 0.8)
        and not (errors or verdict.overgeneralizations or verdict.forbidden)
    )
    return dict(
        valid=valid,
        critical=ratio(len(critical & supported), len(critical)),
        required=required,
        coverage=ratio(len(supported), len(truth)),
        factual_precision=ratio(len(asserted) - errors, len(asserted)),
        hallucination=bool(errors or verdict.forbidden),
        errors=errors,
        assertions=len(asserted),
        evidence=verdict.evidence_valid,
    )


def write_rates(v, p, g):
    return dict(
        valid=v,
        published=p,
        expected=g,
        precision=ratio(v, p),
        recall=ratio(v, g),
        f1=ratio(2 * v, p + g),
    )


def score_write(gold, units, verdicts):
    """units are independently reusable outputs; ids are stable across approval snapshots."""
    by_id = {x["id"]: x for x in units}
    if len(by_id) != len(units):
        raise ValueError("duplicate output unit")
    targets = {t.gold_id: t for t in gold.targets}
    if any(t.requires_confirmation and t.approval is None for t in targets.values()):
        raise ValueError("approval reference unresolved")
    if any((i, g) not in verdicts for i in by_id for g in targets):
        raise ValueError("incomplete match matrix")
    wanted = {
        k
        for k, t in targets.items()
        if t.operation not in ("DUPLICATE", "SKIP")
        and t.approval not in ("reject", "expire")
    }
    published = {x["id"] for x in units if x["status"] == "published"}
    edges = {
        k: v.match for k, v in verdicts.items() if k[0] in by_id and k[1] in targets
    }
    assigned = matching(edges)
    scored = {}
    valid_edges = {}
    for (i, g), match in edges.items():
        if match == "NO_MATCH":
            continue
        u, t = by_id[i], targets[g]
        score = fact_score(t, verdicts[i, g])
        if assigned.get(i) == g:
            scored[i] = score
        if (
            i in published
            and g in wanted
            and score["valid"]
            and u["kind"] == t.kind
            and (t.kind != "preference" or u["key"] == t.key)
            and u["operation"].upper() == t.operation
            and u["scope_ok"]
            and u["source_ok"]
            and u["operation_ok"]
            and u["approval_ok"]
            and (not t.requires_confirmation or u["confirmed"])
        ):
            valid_edges[i, g] = match
    # Score valid publications independently of which duplicate was emitted first.
    valid = matching(valid_edges)
    decisions = [
        (targets[g].decision, by_id[i]["decision"]) for i, g in assigned.items()
    ]
    decisions.extend(
        (t.decision, "SHOULD_SKIP")
        for g, t in targets.items()
        if g not in assigned.values()
    )
    extras = [i for i in by_id if i not in assigned]
    decisions.extend(("SHOULD_SKIP", by_id[i]["decision"]) for i in extras)
    decisions.extend(
        [("SHOULD_SKIP", "SHOULD_SKIP")]
        * max(0, len(gold.negative_targets) - len(extras))
    )
    return {
        **write_rates(len(valid), len(published), len(wanted)),
        "matched": assigned,
        "valid_pairs": valid,
        "facts": scored,
        "decisions": decisions,
        "duplicates": sum(
            bool(x.get("redundant")) for x in units if x["id"] in published
        ),
    }


def aggregate_write(rows):
    summary = write_rates(
        *(sum(r[k] for r in rows) for k in ("valid", "published", "expected"))
    )
    decisions = [pair for r in rows for pair in r["decisions"]]
    categories = {}
    for label in ("SHOULD_WRITE", "SHOULD_CONFIRM", "SHOULD_SKIP"):
        categories[label] = write_rates(
            sum(a == b == label for a, b in decisions),
            sum(b == label for _, b in decisions),
            sum(a == label for a, _ in decisions),
        )
    facts = [f for r in rows for f in r["facts"].values()]
    summary.update(
        selection=categories,
        macro_f1=mean(row["f1"] for row in categories.values()),
        content={
            k: mean(f[k] for f in facts)
            for k in (
                "critical",
                "coverage",
                "factual_precision",
                "hallucination",
                "evidence",
            )
        },
        duplicates=sum(r["duplicates"] for r in rows),
    )
    return summary
