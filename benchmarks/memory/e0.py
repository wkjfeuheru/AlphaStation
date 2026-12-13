"""Controlled E0 experiment, only via the isolated Compose test service."""

import argparse
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import UUID
import os
import json
import sys
from unittest.mock import patch
import httpx
from sqlalchemy import select
from openai import AsyncOpenAI
from finance_multiagent.application import runtime as app
from finance_multiagent.agents.profiles import main_profile
from finance_multiagent.application.research import root_state, memory
from finance_multiagent.application.workspaces import (
    memory_generation as gen,
    memory_worker,
)
from finance_multiagent.application.operations.model_budget import ModelBudget
from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
from finance_multiagent.infrastructure.persistence import session_logs as logs
from finance_multiagent.infrastructure.persistence.models.memory_generation import (
    MemoryGenerationJob,
)

from finance_multiagent.infrastructure.models.openai import OpenAIBackend
from finance_multiagent.infrastructure.storage import embedding
from ..harness.runtime import create_owner, initialize_database
from ..harness.dataset import write_json, digest
from .dataset import spec, parse
from .native import GuardedModel
from .providers import FLASH
from .budget import Ledger, BudgetStop
from .runtime import run_agent, publish, require_isolation
from .report import jsonlines
from .e0_cases import CASES, delivery_error


class VectorTransport(httpx.BaseTransport):
    """Preserve the production embedding adapter and account for every physical POST."""

    def __init__(self, ledger):
        self.ledger = ledger

    def handle_request(self, request):
        data = json.loads(request.content)
        if (
            str(request.url) != embedding.DEFAULT_URL + "/embeddings"
            or data["model"] != "text-embedding-v4"
        ):
            raise BudgetStop("unexpected embedding endpoint")
        signature = digest(data)
        key = digest(["pilot", "vector-v2", signature])
        file = self.ledger.path.parent / "receipts" / (key + ".json")
        prior = self.ledger.reserve(
            "pilot", key, data["model"], signature, len(request.content) + 1024, 0
        )
        if prior:
            record = parse(file.read_text(encoding="utf8"))
            if digest(record) != prior:
                raise BudgetStop("embedding receipt mismatch")
        else:
            start = monotonic()
            try:
                with httpx.HTTPTransport(retries=0, trust_env=False) as t:
                    response = t.handle_request(request)
                    try:
                        response.read()
                        if response.status_code != 200:
                            raise BudgetStop(f"embedding HTTP {response.status_code}")
                        body = response.json()
                    finally:
                        response.close()
                n = body["usage"]["total_tokens"]
                record = dict(
                    hash=signature,
                    model=data["model"],
                    usage=body["usage"],
                    elapsed=monotonic() - start,
                    body=body,
                )
                write_json(file, record)
            except BaseException:
                self.ledger.unknown(key)
                raise
            self.ledger.settle(key, n, 0, digest(record))
        return httpx.Response(200, json=record["body"], request=request)


class Native(OpenAIBackend):
    """A separate HTTP client per event loop, no SDK retries."""

    def __init__(self):
        self.model = FLASH

    async def complete(self, request, context):
        async with AsyncOpenAI(
            api_key=os.environ["FMA_MODEL_KEY"],
            base_url="https://api.deepseek.com",
            max_retries=0,
            timeout=90,
        ) as client:
            return await OpenAIBackend(client, model=FLASH).complete(request, context)


def campaign(root):
    marker = root.parent / "campaign-v1.identity"
    if (
        root.name != "campaign-v1"
        or not marker.is_file()
        or not (root / "campaign.sqlite").is_file()
    ):
        raise BudgetStop("campaign missing")
    ledger = Ledger(root, spec())
    if (
        ledger.identity != marker.read_text(encoding="utf8").strip()
        or ledger.summary()["bounded_loss"] < 1
        or ledger.summary()["blocking"]
    ):
        raise BudgetStop("campaign identity or reconciliation")
    return ledger


def execute(factory, ledger, key, owner, ws, plan, question, arm="B"):
    from finance_multiagent.application.research.root_worker import _heartbeat

    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    heartbeat.start()
    try:
        result, obs = run_agent(
            factory,
            owner=owner,
            workspace=ws,
            session=str(plan),
            question=question,
            mode="direct",
            arm=arm,
            tools=[],
            model=GuardedModel(Native(), ledger, "pilot", "E0-session-" + key),
            budget=ModelBudget(ws, "leader", plan_id=plan),
            should_stop=stopped.is_set,
        )
        error = delivery_error(key)
        with factory() as s:
            if error:
                root_state.emit(
                    s, plan, "agent.result", {"_log": {"answer": result[0]}}
                )
                root_state.fail(s, owner, error)
            else:
                root_state.finish(
                    s, owner, {"summary": result[0]}, checkpoint=result[2]
                )
            s.commit()
        return dict(answer=result[0], failure=error, rounds=obs.rounds, raw=obs.raw)
    finally:
        done.set()
        heartbeat.join()


def archive(factory, store, plan):
    deadline = monotonic() + 90
    while logs.archive_one(factory, store):
        if monotonic() > deadline:
            raise TimeoutError("archive")
    with factory() as s:
        return logs.read(s, store, plan)


def distill(factory, ledger, key, plan, store, out):
    trace = archive(factory, store, plan)
    jsonlines(out / "events.jsonl", trace)
    if not any(
        e["type"] in ("plan.failed", "plan.succeeded", "plan.cancelled") for e in trace
    ):
        raise ValueError("terminal event missing")
    with factory() as s:
        gen.schedule(s, plan)
        s.commit()
        jobs = {
            j.kind: j.id
            for j in s.scalars(
                select(MemoryGenerationJob).where(MemoryGenerationJob.stream_id == plan)
            )
        }
    if set(jobs) != {"intent", "distillation"}:
        raise ValueError("expected two jobs")
    summaries = []
    for kind in ("intent", "distillation"):
        job_id = jobs[kind]
        model = GuardedModel(Native(), ledger, "pilot", "E0-" + key + "-" + kind)
        with patch.object(app, "chat_model", return_value=model):
            for _ in range(16):
                archive(factory, store, plan)
                advanced = memory_worker.run_one(
                    factory, store, memory_worker.complete, job_id=job_id
                )
                with factory() as s:
                    row = s.get(MemoryGenerationJob, job_id)
                    status = row.status
                    if status == "pending" and advanced and not row.error:
                        continue
                    summaries.append(
                        dict(
                            kind=kind,
                            status=status,
                            error=row.error,
                            calls=row.calls,
                            progress=row.progress,
                        )
                    )
                    write_json(out / "jobs.json", summaries)
                    if (
                        status == "failed"
                        and row.error == "memory_model_invalid"
                        and kind == "distillation"
                    ):
                        # Retain a truncated terminal result as a failed observation.
                        print(key, "distillation failed", row.error, flush=True)
                        break
                    if status not in ("completed", "skipped"):
                        raise RuntimeError(f"{key} {kind}: {status} {row.error}")
                    break
            else:
                raise RuntimeError("excessive batches")
    candidates = publish(factory, plan, monotonic() + 90)
    trace = archive(factory, store, plan)
    jsonlines(out / "archived.jsonl", trace)
    write_json(out / "candidates.json", candidates)
    print(
        key,
        [(j["kind"], j["status"]) for j in summaries],
        [(c["kind"], c["origin"], c["status"]) for c in candidates],
        flush=True,
    )


def run_case(factory, ledger, base, key, question):
    out = base / key
    if (out / "candidates.json").exists():
        return
    out.mkdir(exist_ok=True)
    identity = out / "source.json"
    if identity.exists():
        data = parse(identity.read_text(encoding="utf8"))
        if data["question"] != question or not (out / "agent.json").exists():
            raise ValueError("incomplete source, reconcile before resuming")
        plan = UUID(data["plan"])
        ws = UUID(data["workspace"])
    else:
        owner, ws, plan = create_owner(
            factory, dict(instruction=question), main_profile()
        )
        write_json(identity, dict(question=question, workspace=str(ws), plan=str(plan)))
        os.environ["FMA_S5_EMBED_WORKSPACES"] = str(ws)
        answer = execute(factory, ledger, key, owner, ws, plan, question)
        write_json(out / "agent.json", answer)
    os.environ["FMA_S5_EMBED_WORKSPACES"] = str(ws)
    distill(factory, ledger, key, plan, FileSessionLogs("/workspaces/e0-archive"), out)


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--live", action="store_true")
    args.add_argument("keys", nargs="+")
    a = args.parse_args()
    if not a.live or os.getenv("POSTGRES_DB") != "harness_bench_e0m9_s1_test":
        raise ValueError("E0 isolated test stack and explicit live required")
    root = Path("/results/campaign-v1")
    ledger = campaign(root)
    keys = json.loads(sys.stdin.readline())
    os.environ.update(
        MODEL_STANDARD=FLASH,
        MODEL_PRICE_STANDARD="8",
        FMA_MODEL_KEY=keys["deepseek"],
        DASHSCOPE_API_KEY=keys["dashscope"],
        FMA_SESSION_LOG_ENABLED="1",
        FMA_MEMORY_GENERATION="1",
        FMA_S5_SEMANTIC_MEMORY="1",
        FMA_RESEARCH_BUDGET_CONFIG=json.dumps(
            dict(
                tokens={"limit": 120000},
                tool_calls={"limit": 100},
                execution_ms={"limit": 600000},
                recoveries={"limit": 3},
                cost_cny={"limit": 2},
            )
        ),
    )
    factory = initialize_database()
    require_isolation(factory)
    if gen.thresholds() != {"experience": 0.90, "preference": 0.90}:
        raise ValueError("baseline thresholds changed")
    provider = embedding.DashScope(
        embedding.DEFAULT_URL, keys["dashscope"], transport=VectorTransport(ledger)
    )
    base = root / "sessions"
    base.mkdir(exist_ok=True)
    with patch.object(memory.embedding, "provider", return_value=provider):
        for key in a.keys:
            if key == "pairs":
                from .e0_recall import followups

                followups(factory, ledger, execute)
                continue
            if key == "retrieval":
                from .e0_recall import retrieval

                retrieval(factory, ledger, execute)
                continue
            if key not in dict(CASES):
                raise ValueError("unknown diagnostic")
            run_case(factory, ledger, base, key, dict(CASES)[key])
            print(ledger.summary(), flush=True)
    write_json(root / "usage/cost_summary.json", ledger.summary())


if __name__ == "__main__":
    main()
