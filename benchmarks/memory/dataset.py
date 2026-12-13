"""Validate split integrity, source references, quotas and complete qrels."""

from pathlib import Path
from collections import Counter
import json
import hashlib
import yaml
from ..harness.dataset import write_json, digest
from .contracts import Case, Query, Pair, Qrel, WriteGold, Memory, Spec

DEFAULT = Path(__file__).with_name("config") / "v1.yaml"
TABLES = {
    "cases": Case,
    "queries": Query,
    "reuse": Pair,
    "qrels": Qrel,
    "corpus": Memory,
    "write_gold": WriteGold,
}


def spec(path=DEFAULT):
    return Spec.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def unique(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError(f"duplicate key {k}")
        out[k] = v
    return out


def parse(line):
    value = json.loads(line, object_pairs_hook=unique)
    json.dumps(value, allow_nan=False)
    return value


def rows(path, cls=None):
    with Path(path).open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            try:
                item = parse(line)
                yield cls.model_validate(item) if cls else item
            except ValueError as exc:
                raise ValueError(f"invalid record {Path(path).name}:{n}") from exc


def local(root, ref):
    root = Path(root).resolve()
    path = (root / ref).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("missing or escaped dataset reference")
    return path


def index(items, field):
    return unique((getattr(item, field), item) for item in items)


def quotas(cases, memories, queries, pairs):
    def check(counts, expected):
        if counts != expected:
            raise ValueError(f"quota mismatch {counts} expected {expected}")

    for split, counts in [("dev", (48, 48, 4)), ("test", (192, 192, 20))]:
        check(
            Counter(c.task_type for c in cases if c.split == split),
            dict(zip(("write", "recall", "reuse"), counts)),
        )
    writes = [c for c in cases if c.task_type == "write"]
    for i in range(1, 5):
        check(
            Counter(c.primary for c in writes if c.path == f"W{i}"),
            {"SHOULD_WRITE": 30, "SHOULD_CONFIRM": 12, "SHOULD_SKIP": 18},
        )
    check(
        Counter(c.provenance for c in writes),
        {"controlled": 120, "manual": 72, "adversarial": 48},
    )
    check(
        Counter(c.scenario for c in writes),
        dict(
            financials=36,
            metrics=36,
            comparison=30,
            valuation=30,
            market=24,
            tools=30,
            report=30,
            planning=24,
        ),
    )
    for tag, count in dict(
        update=20,
        conflict=20,
        duplicate=20,
        multiple=20,
        denial=12,
        failure=24,
        unverified=12,
        truncated=12,
    ).items():
        if sum(tag in c.tags for c in writes) < count:
            raise ValueError(f"insufficient {tag}")
    check(Counter(m.kind for m in memories), dict(preference=60, experience=240))
    check(
        Counter(m.category for m in memories if m.kind == "experience"),
        dict(success=144, failure=72, boundary=24),
    )
    check(Counter(q.kind for q in queries), dict(preference=60, experience=180))
    check(
        Counter(c.scenario for c in cases if c.task_type == "recall"),
        dict(
            normal=12,
            session=8,
            update=10,
            isolation=10,
            invalid=8,
            override=6,
            budget=6,
            direct=24,
            rewrite=30,
            implicit=30,
            transfer=24,
            multiple=18,
            distractor=24,
            empty=18,
            access=12,
        ),
    )
    check(
        Counter((c.scenario, c.split) for c in cases if c.task_type == "reuse"),
        {(f"U{i}", s): n for i in range(1, 5) for s, n in [("dev", 1), ("test", 5)]},
    )
    if sum(len(p.modes) == 2 for p in pairs) != 8:
        raise ValueError("expected eight crossover pairs")


def validate(root, *, formal=True):
    root = Path(root)
    tables = {
        k: list(rows(local(root, k + ".jsonl"), cls)) for k, cls in TABLES.items()
    }
    cases = index(tables["cases"], "case_id")
    memories = index(tables["corpus"], "memory_id")
    queries = index(tables["queries"], "query_id")
    pairs = index(tables["reuse"], "pair_id")
    groups = {}
    files = {k + ".jsonl" for k in TABLES}
    for c in cases.values():
        if groups.setdefault(c.group_id, c.split) != c.split:
            raise ValueError("group crosses split")
        files.add(c.input_ref)
        if c.initial_state_ref:
            files.add(c.initial_state_ref)
    for kind, table in [
        ("write", "write_gold"),
        ("recall", "queries"),
        ("reuse", "reuse"),
    ]:
        if set(index(tables[table], "case_id")) != {
            c.case_id for c in cases.values() if c.task_type == kind
        }:
            raise ValueError(f"case coverage mismatch {kind}")
    for gold in tables["write_gold"]:
        case = cases[gold.case_id]
        events = unique((e["event_id"], e) for e in rows(local(root, case.input_ref)))
        if case.trigger_event_id not in events:
            raise ValueError("missing trigger")
        for t in gold.targets:
            if not set(t.source_event_ids) <= events.keys():
                raise ValueError("missing evidence")
            if t.kind == "preference" and any(
                events[e]["type"]
                not in (
                    "user.message",
                    "turn.queued",
                    "turn.steer_received",
                    "supplement.received",
                    "plan.created",
                )
                or events[e]["actor_id"] != case.actor_ref
                for e in t.source_event_ids
            ):
                raise ValueError("preference requires user evidence")
    for p in pairs.values():
        files.update([p.source_task_ref, p.followup_task_ref, p.oracle_ref])
        if (
            len(set(p.modes)) != len(p.modes)
            or len(p.modes) > 1
            and cases[p.case_id].split != "test"
        ):
            raise ValueError("invalid crossover")
    for m in memories.values():
        files.update((m.source_ref, m.visibility_ref))
    for q in queries.values():
        if q.kind == "preference":
            loaded = set(q.expected_loaded)
            if (
                loaded.intersection(q.expected_excluded)
                or not set(q.expected_applied + q.overridden) <= loaded
                or set(q.overridden).intersection(q.expected_applied)
            ):
                raise ValueError("inconsistent preference labels")
            for ident in loaded:
                if (
                    memories[ident].kind != "preference"
                    or memories[ident].namespace != cases[q.case_id].workspace_ref
                ):
                    raise ValueError("invalid preference namespace")
    labels = unique(((r.query_id, r.memory_id), r) for r in tables["qrels"])
    for (qid, mid), r in labels.items():
        m = memories[mid]
        c = cases[queries[qid].case_id]
        if (
            m.kind != "experience"
            or queries[qid].kind != "experience"
            or m.revision != r.revision
        ):
            raise ValueError("invalid qrel reference")
        if r.validity == "VALID" and (
            m.namespace != c.workspace_ref
            or (c.scenario == "empty" and r.relevance >= 2)
        ):
            raise ValueError("invalid valid-memory label")
    expected = sum(q.kind == "experience" for q in queries.values()) * sum(
        m.kind == "experience" for m in memories.values()
    )
    if len(labels) != expected:
        raise ValueError("incomplete qrels")
    if formal:
        quotas(cases.values(), memories.values(), queries.values(), pairs.values())
    hashes = {
        f: hashlib.sha256(local(root, f).read_bytes()).hexdigest()
        for f in sorted(files)
    }
    return {
        "counts": {k: len(v) for k, v in tables.items()},
        "files": hashes,
        "digest": digest(hashes),
    }


def freeze_dataset(source, target, seed):
    import tempfile

    source, target = Path(source), Path(target)
    if target.exists() or target.resolve().is_relative_to(source.resolve()):
        raise ValueError("require new, separate freeze directory")
    manifest = validate(source)
    manifest["seed"] = seed
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        for ref in manifest["files"]:
            dest = stage / ref
            if (
                Path(ref).is_absolute()
                or ".." in Path(ref).parts
                or not dest.resolve().is_relative_to(stage.resolve())
            ):
                raise ValueError("unsafe freeze path")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(local(source, ref).read_bytes())
        if (
            validate(stage)["digest"] != manifest["digest"]
            or (stage / "manifest.json").exists()
        ):
            raise ValueError("dataset changed or reserved name")
        write_json(stage / "manifest.json", manifest)
        stage.rename(target)
    return manifest
