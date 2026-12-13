"""Run inside an isolated benchmark process. No application code depends on this module."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from collections import Counter
from threading import Lock
from time import monotonic, sleep
from unittest.mock import patch
from uuid import UUID, uuid5
import os
from sqlalchemy import select

from finance_multiagent.application.research import memory
from finance_multiagent.application.workspaces import (
    memory_generation as generation,
    memory_worker,
)
from finance_multiagent.infrastructure.persistence import session_logs as logs
from finance_multiagent.infrastructure.persistence.models.memory_generation import (
    MemoryCandidate,
    MemoryGenerationJob,
    SessionLogStream,
)
from finance_multiagent.infrastructure.persistence.models.models import Plan, Workspace
from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
from finance_multiagent.harness.capabilities.memory import prompts
from finance_multiagent.harness.capabilities.context.middleware import ContextFragment
from finance_multiagent.harness.capabilities.context.service import render
from ..harness.dataset import digest


def require_isolation(factory):
    database = factory.kw["bind"].url.database
    if (
        not database
        or not database.endswith("_s1_test")
        or database != os.getenv("POSTGRES_DB")
    ):
        raise ValueError("requires an isolated harness test database")
    if not logs.enabled() or not generation.enabled():
        raise ValueError("enable isolated session logs and memory generation")
    if os.getenv("FMA_QDRANT_URL") != "http://qdrant:6333":
        raise ValueError("isolated compose Qdrant required")


def candidate_record(row):
    return dict(
        id=str(row.id),
        target=str(row.target_id) if row.target_id else None,
        version=row.version,
        expected_revision=row.expected_revision,
        origin=row.origin,
        kind=row.kind,
        status=row.status,
        operation=row.operation,
        reason=row.reason,
        content=row.content,
        score=float(row.confidence),
        source=str(row.source_id),
    )


def replay_write(factory, plan_id, events, log_root, model, *, timeout=60):
    """Rehydrate one ordered plan stream. Callback supplies a metered provider or an explicit test fixture."""
    require_isolation(factory)
    storage = FileSessionLogs(log_root)
    deadline = monotonic() + timeout
    remap = {}
    jobs = []
    with factory() as s:
        plan = s.get(Plan, plan_id)
        ws = plan.workspace_id
        actor = s.get(Workspace, ws).owner_id
        if s.get(SessionLogStream, plan_id):
            raise ValueError("replay requires a fresh stream")
        origin = set()
        for seq, e in enumerate(events, 1):
            if e["event_id"] in remap or e.get("seq", seq) != seq:
                raise ValueError("duplicate or out-of-order event")
            origin.add((e.get("workspace_id"), e.get("session_id"), e.get("plan_id")))
            if len(origin) > 1 or e.get("turn_id") or e["type"].startswith("memory."):
                raise ValueError("expected one plan stream without decision history")
            key = uuid5(plan_id, e["event_id"])
            remap[e["event_id"]] = str(key)
            logs.append(
                s,
                workspace=ws,
                actor=actor if e.get("actor_id") else None,
                stream=plan_id,
                plan_id=plan_id,
                event_id=key,
                kind=e["type"],
                payload=e["payload"],
            )
        if not remap or e["type"] not in (
            "plan.succeeded",
            "plan.failed",
            "plan.cancelled",
        ):
            raise ValueError("missing terminal event")
        plan.execution_status = e["type"].split(".")[1].upper()
        generation.schedule(s, plan_id)
        ids = list(
            s.scalars(
                select(MemoryGenerationJob.id)
                .where(MemoryGenerationJob.stream_id == plan_id)
                .order_by(MemoryGenerationJob.created_at)
            )
        )
        if not ids:
            raise ValueError("no memory jobs")
        s.commit()

    def check_time():
        if monotonic() > deadline:
            raise TimeoutError(f"archive or publication deadline reached: {plan_id}")

    while logs.archive_one(factory, storage):
        check_time()
    with factory() as s:
        trace = logs.read(s, storage, plan_id)
        if [e["event_id"] for e in trace] != list(remap.values()):
            raise ValueError("archive mismatch")
        ids.sort(
            key=lambda key: (
                s.get(MemoryGenerationJob, key).kind != "intent",
                list(remap.values()).index(
                    str(s.get(MemoryGenerationJob, key).source_id)
                ),
            )
        )
    for ident in ids:
        while True:
            check_time()
            # Intent processing can append confirmation events to the same stream.
            while logs.archive_one(factory, storage):
                check_time()
            advanced = memory_worker.run_one(factory, storage, model, job_id=ident)
            with factory() as s:
                job = s.get(MemoryGenerationJob, ident)
                if job.status == "pending" and advanced and not job.error:
                    continue
                jobs.append(
                    dict(
                        job_id=str(ident),
                        kind=job.kind,
                        status=job.status,
                        error=job.error,
                        calls=job.calls,
                        source=str(job.source_id),
                        thresholds=job.progress.get("thresholds"),
                    )
                )
                break
        if jobs[-1]["status"] not in ("skipped", "completed"):
            break
    publication = publish(factory, plan_id, deadline)
    while logs.archive_one(factory, storage):
        check_time()
    with factory() as s:
        logs.read(s, storage, plan_id)
    return dict(
        event_ids=remap, archive_sha256=digest(trace), jobs=jobs, candidates=publication
    )


def publish(factory, stream, deadline):
    require_isolation(factory)
    while monotonic() <= deadline:
        with factory() as s:
            generation.publish_ready(s)
            s.commit()
            result = [
                candidate_record(r)
                for r in s.scalars(
                    select(MemoryCandidate).where(MemoryCandidate.stream_id == stream)
                )
            ]
        if not any(r["status"] in ("accepted", "publishing") for r in result):
            return result
        # An accepted record can be blocked by the embedding allowlist. A
        # publishing record already has a job, possibly waiting for backoff.
        if not any(r["status"] == "publishing" for r in result):
            return result
        if not memory.process_one():
            sleep(min(0.25, max(0, deadline - monotonic())))
    raise TimeoutError("memory publication deadline")


def replay_decisions(factory, stream, actor, decisions, log_root, *, timeout=60):
    """Replay ordered H2 decisions on an isolated copy. Never infer a verdict."""
    require_isolation(factory)
    deadline = monotonic() + timeout
    storage = FileSessionLogs(log_root)
    history = []
    for decision in decisions:
        if monotonic() >= deadline:
            raise TimeoutError("H2 replay deadline")
        key = UUID(str(decision["id"]))
        verdict = decision["decision"]
        content, fields = decision.get("content"), decision.get("fields")
        if verdict not in ("accept", "edit", "reject", "merge", "expire"):
            raise ValueError("unknown H2 decision")
        if verdict in ("edit", "merge") and not (content and content.strip()):
            raise ValueError("complete revised text required")
        if verdict in ("reject", "accept", "expire") and (
            fields is not None or content is not None
        ):
            raise ValueError("only edit and merge permit changes")
        with factory() as session:
            row = session.get(MemoryCandidate, key, with_for_update=True)
            if not row or row.stream_id != stream or row.actor_id != actor:
                raise ValueError("candidate outside the replay")
            if verdict == "expire":
                # Only the production expiry process may expire a record.
                if (
                    row.version != decision["version"]
                    or row.status != "pending"
                    or row.expires_at > generation.now()
                ):
                    raise ValueError("candidate is not due for expiry")
            else:
                if verdict == "merge" and (row.operation != "merge" or not fields):
                    raise ValueError("expected a merge candidate and complete fields")
                generation.decide(
                    session,
                    key,
                    actor,
                    version=decision["version"],
                    decision="reject" if verdict == "reject" else "accept",
                    content=content,
                    fields=fields,
                )
            session.commit()
        candidates = publish(factory, stream, deadline)
        while logs.archive_one(factory, storage):
            if monotonic() >= deadline:
                raise TimeoutError("H2 archive deadline")
        with factory() as session:
            logs.read(session, storage, stream)
        current = next(c for c in candidates if c["id"] == str(key))
        if verdict == "expire" and current["status"] != "expired":
            raise ValueError("expiry not observed")
        history.append({"decision": verdict, "candidate": current})
        if current["status"] in ("pending", "accepted", "publishing"):
            break
    return history


def reference(item):
    return {"id": item["id"], "revision": item["revision"], "kind": item["kind"]}


def delivery(items, messages):
    """Match by actual projection without disclosing hidden IDs to the model."""
    fingerprints = [
        digest(render(ContextFragment("", "memory", prompts.render(item))))
        for item in items
    ]
    count = Counter(fingerprints)
    sent = Counter(map(digest, messages))
    delivered, ambiguous = [], []
    for key, item in zip(fingerprints, items):
        if sent[key]:
            (delivered if sent[key] == count[key] else ambiguous).append(
                reference(item)
            )
    return delivered, ambiguous


_observation = Lock()


@dataclass
class Observation:
    raw: list = field(default_factory=list)
    rounds: list = field(default_factory=list)
    current: list = field(default_factory=list)

    def snapshot(self, round_index=0, dispatch_index=0, *, aliases=None):
        """Flatten one real provider request, retaining rank order and revision."""
        entry = self.rounds[round_index]
        dispatch = entry["dispatches"][dispatch_index]
        raw = self.raw[entry["r1_ref"]] if entry["r1_ref"] is not None else []

        def translate(values):
            return [
                dict(item, id=(aliases or {}).get(item["id"], item["id"]))
                for item in values
            ]

        return {
            "r1": translate(raw),
            "r2": translate(entry["r2"]),
            "r3": translate(dispatch["r3"]),
            "ambiguous": translate(dispatch["ambiguous"]),
            "input_digest": dispatch["input_digest"],
            "attempt": dispatch["attempt"],
            "degraded": entry.get("degraded", False),
        }

    def sent(self, request):
        if not self.rounds:
            raise ValueError("no refresh for this model call")
        delivered, ambiguous = delivery(self.current, request.messages)
        self.rounds[-1]["dispatches"].append(
            dict(
                r3=delivered,
                ambiguous=ambiguous,
                input_digest=digest(request.messages),
                attempt=request.attempt_id,
            )
        )


@contextmanager
def observe_recall(workspace):
    """Single-run process only. Calls the original functions and restores them even on failure."""
    if not _observation.acquire(blocking=False):
        raise RuntimeError("concurrent observation requires separate processes")
    trace = Observation()
    query = memory.Vectors.query
    refresh = memory.refresh_recalled

    def raw(vectors, vector, ws, ids):
        points = query(vectors, vector, ws, ids)
        if str(ws) == str(workspace):
            trace.raw.append(
                [
                    dict(
                        point=str(p["id"]),
                        id=(p.get("payload") or {}).get("logical_id"),
                        revision=(p.get("payload") or {}).get("revision"),
                        score=p.get("score"),
                    )
                    for p in points
                ]
            )
        return points

    def checked(ws, actor, cached):
        result = refresh(ws, actor, cached)
        if str(ws) == str(workspace):
            trace.current = list(result)
            trace.rounds.append(
                dict(
                    r1_ref=len(trace.raw) - 1 if trace.raw else None,
                    r2=list(map(reference, result)),
                    dispatches=[],
                )
            )
        return result

    try:
        with (
            patch.object(memory.Vectors, "query", raw),
            patch.object(memory, "refresh_recalled", checked),
        ):
            yield trace
    finally:
        _observation.release()


class ObservedModel:
    def __init__(self, model, observation):
        self.model = model
        self.observation = observation

    def __getattr__(self, attr):
        return getattr(self.model, attr)

    async def complete(self, request, context):
        self.observation.sent(request)
        return await self.model.complete(request, context)


def run_agent(
    factory,
    *,
    owner,
    workspace,
    session,
    question,
    mode,
    arm,
    tools,
    model,
    budget,
    should_stop,
    saver=None,
    output_schema=None,
    instructions=None,
):
    """Execute one already-isolated, authorized arm under its native research owner.

    Oracle state must be prepared in an isolated workspace by the caller. The original
    role, gateway, budget, checkpoint fencing and context middleware all still run.
    """
    from finance_multiagent.application import runtime as app
    from finance_multiagent.agents.profiles import main_profile
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.infrastructure.persistence.checkpoints import (
        SqlCheckpointStore,
    )
    from .native import GuardedModel

    require_isolation(factory)
    if mode not in ("direct", "ptc") or arm not in ("A", "B", "C"):
        raise ValueError("unexpected execution arm")
    if workspace != budget.workspace_id or not owner or not session:
        raise ValueError("isolated execution identity required")
    if (
        not isinstance(model, GuardedModel)
        and os.environ.get("MODEL_STANDARD") != "offline-fixture"
    ):
        raise ValueError("paid model requires campaign guard")
    profile = main_profile().model_copy(
        update={
            "planning": "off",
            "delegate": False,
            "skills": False,
            "ptc": mode == "ptc",
            "child_ptc": False,
            "memory": "off" if arm == "A" else "read",
        }
    )
    marker = ROOT_OWNER.set(owner)
    try:
        with observe_recall(workspace) as obs:
            enabled = arm != "A"
            result = app.run_agent(
                mode="task",
                tools=tools,
                checkpoint_thread="memory-eval:" + session,
                user_text=question,
                on_token=lambda *_: None,
                should_stop=should_stop,
                model=ObservedModel(model, obs) if enabled else model,
                profile=profile,
                saver=saver or SqlCheckpointStore(factory.kw["bind"]),
                budget=budget,
                output_schema=output_schema,
                prompt=instructions,
            )
            return result, obs
    finally:
        ROOT_OWNER.reset(marker)
