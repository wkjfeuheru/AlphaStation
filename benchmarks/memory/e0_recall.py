"""Isolated E0 replay: fresh follow-up plans and a dedicated draft-only corpus."""

from random import Random
from uuid import UUID, uuid5
import os
from time import monotonic
from finance_multiagent.agents.profiles import main_profile
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.application.research import admission, root_state, memory
from finance_multiagent.application.research.contracts.model import empty_contract
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.ids import encode_id
from ..harness.runtime import create_owner
from ..harness.dataset import write_json, digest
from .e0_cases import FOLLOWUPS
from .e0_corpus import drafts, queries
from .dataset import parse
from .report import jsonlines


def new_plan(factory, ws, text):
    with factory() as s:
        marker = actor_id.set(s.get(Workspace, ws).owner_id)
        try:
            plan = admission.admit(
                s,
                {"workspace_id": encode_id("ws", ws), "objective": text},
                classify=lambda _: dict(
                    intent="research",
                    scope={},
                    completion="benchmark structured answer",
                    dynamic=False,
                    programmatic=False,
                    missing=[],
                    reason="fixed experiment",
                ),
            )
            plan.root_spec = {
                **plan.root_spec,
                "harness_profile": main_profile().to_dict(),
            }
            plan.orchestration = {
                **plan.orchestration,
                "research_contract": {
                    **empty_contract(),
                    "initialized": True,
                    "status": "ready",
                    "processed_sources": ["request"],
                },
            }
            owner = root_state.claim(s, plan.id)
            if not owner:
                raise ValueError("fresh plan unavailable")
            s.commit()
            return owner, ws, plan.id
        finally:
            actor_id.reset(marker)


def followups(factory, ledger, execute):
    root = ledger.path.parent
    folder = root / "pairs"
    folder.mkdir(exist_ok=True)
    for key, (text, pref, value) in FOLLOWUPS.items():
        source = root / "sessions" / key
        workspace = UUID(
            parse((source / "source.json").read_text(encoding="utf8"))["workspace"]
        )
        if not (source / "candidates.json").exists():
            raise ValueError("source not settled")
        arms = list("ABC")
        Random(digest([ledger.spec.seed, key, "direct", 0])).shuffle(arms)
        for arm in arms:
            name = key + "-" + arm
            dest = folder / (name + ".json")
            if dest.exists():
                continue
            if arm == "B":
                owner, ws, plan = new_plan(factory, workspace, text)
            else:
                owner, ws, plan = create_owner(
                    factory, dict(instruction=text), main_profile()
                )
                if arm == "C":
                    with factory() as s:
                        actor = s.get(Workspace, ws).owner_id
                        memory.write_preference(
                            s,
                            ws,
                            actor,
                            pref,
                            dict(text=value, conditions=""),
                            uuid5(ws, key),
                            expected=0,
                        )
                        s.commit()
            os.environ["FMA_S5_EMBED_WORKSPACES"] = str(ws)
            result = execute(factory, ledger, name, owner, ws, plan, text, arm)
            write_json(
                dest,
                dict(
                    source=key,
                    workspace=str(ws),
                    plan=str(plan),
                    arm=arm,
                    order=arms,
                    question=text,
                    **result,
                ),
            )
            print(name, "rounds", len(result["rounds"]), flush=True)


def vector_cache(corpus, provider):
    """Batch only the static corpus. Queries go through the single-text adapter."""
    import math
    import httpx
    from finance_multiagent.harness.capabilities.memory.prompts import embedding_text
    from finance_multiagent.infrastructure.storage.embedding import safe_text

    texts = [safe_text(embedding_text(m.value)) for m in corpus]
    vectors = {}
    with httpx.Client(
        transport=provider.transport, timeout=60, trust_env=False
    ) as client:
        for i in range(0, len(texts), 10):
            batch = texts[i : i + 10]
            result = client.post(
                provider.root + "/embeddings",
                headers={"Authorization": "Bearer " + provider.key},
                json={
                    "model": provider.model,
                    "input": batch,
                    "dimensions": provider.dimensions,
                    "encoding_format": "float",
                },
            ).json()
            if result["model"] != provider.model or sorted(
                r["index"] for r in result["data"]
            ) != list(range(len(batch))):
                raise ValueError("batch index/model mismatch")
            for item in result["data"]:
                value = item["embedding"]
                if (
                    len(value) != provider.dimensions
                    or not all(map(math.isfinite, value))
                    or not any(value)
                ):
                    raise ValueError("invalid embedding")
                vectors[batch[item["index"]]] = value

    class Published:
        collection = provider.collection
        dimensions = provider.dimensions

        def embed(self, text):
            return vectors[safe_text(text)]

    return Published()


def retrieval(factory, ledger, execute):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch

    folder = ledger.path.parent / "retrieval"
    folder.mkdir(exist_ok=True)
    corpus = drafts()
    records = [m.model_dump() for m in corpus]
    corpus_digest = digest(records)
    state = folder / "workspace.json"
    if not state.exists():
        owner, ws, plan = create_owner(
            factory, dict(instruction="导入隔离的合成检索样本"), main_profile()
        )
        with factory() as s:
            root_state.finish(s, owner, {"summary": "仅用于本地样本装配"})
            s.commit()
        write_json(
            state,
            dict(workspace=str(ws), digest=corpus_digest),
        )
    record = parse(state.read_text(encoding="utf8"))
    if record["digest"] != corpus_digest:
        raise ValueError("corpus changed")
    ws = UUID(record["workspace"])
    os.environ["FMA_S5_EMBED_WORKSPACES"] = str(ws)
    jsonlines(folder / "drafts.jsonl", records)
    del records
    cache = vector_cache(corpus, memory.embedding.provider())
    print("validated embeddings", len(corpus), flush=True)
    aliases = {}
    with factory() as s:
        actor = s.get(Workspace, ws).owner_id
        for m in corpus:
            job = memory.enqueue(
                s,
                workspace=ws,
                actor=actor,
                source_event=uuid5(ws, m.memory_id),
                kind="experience",
                content=m.value,
                source=dict(evidence_status="unverified", ref=m.source_ref),
            )
            aliases[str(job.logical_id)] = m.memory_id
        s.commit()
    write_json(folder / "aliases.json", aliases)
    deadline = monotonic() + 1200

    def process():
        while memory.process_one():
            if monotonic() > deadline:
                raise TimeoutError("publication timeout")

    with (
        patch.object(memory.embedding, "provider", return_value=cache),
        ThreadPoolExecutor(max_workers=4) as executor,
    ):
        tasks = [executor.submit(process) for _ in range(4)]
        for task in tasks:
            task.result()
    with factory() as s:
        actual = {
            str(h.logical_id)
            for h in s.query(memory.MemoryHead).filter_by(workspace_id=ws).all()
        }
        if actual != set(aliases):
            raise ValueError(f"only {len(actual)} published")
    for query in queries():
        dst = folder / (query.query_id + ".json")
        if dst.exists():
            continue
        owner, ws, plan = new_plan(factory, ws, query.query)
        result = execute(factory, ledger, query.query_id, owner, ws, plan, query.query)
        write_json(dst, dict(query=query.model_dump(), plan=str(plan), **result))
        print(query.query_id, "rounds", len(result["rounds"]), flush=True)
