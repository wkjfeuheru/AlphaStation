"""Budget sharing and authorized continuation on isolated durable stores."""
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.application.workspaces import memory_generation as service, memory_worker as worker
from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
from finance_multiagent.infrastructure.persistence import session_logs as logs
from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
from finance_multiagent.infrastructure.persistence.models.models import Plan, Workspace
from finance_multiagent.shared.errors import DomainError

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


@pytest.fixture
def job(factory, planned, tmp_path, monkeypatch):
    monkeypatch.setenv("FMA_MEMORY_GENERATION", "1")
    monkeypatch.setenv("FMA_MEMORY_MAX_CALLS", "2")
    source = uuid4()
    with factory() as s:
        plan = s.get(Plan, planned)
        plan.execution_status = "FAILED"
        ws = plan.workspace_id
        actor = s.get(Workspace, ws).owner_id
        for _ in range(3):
            logs.append(s, workspace=ws, stream=planned, event_id=uuid4(), kind="tool.result",
                        payload={"text": "A" * 7000}, actor=actor, plan_id=planned)
        logs.append(s, workspace=ws, stream=planned, event_id=source, kind="plan.failed",
                    payload={}, actor=actor, plan_id=planned)
        service.schedule(s, planned)
        s.commit()
        ident = s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id == source))
    storage = FileSessionLogs(tmp_path)
    while logs.archive_one(factory, storage):
        pass
    yield SimpleNamespace(actor=actor, workspace=ws, id=ident, storage=storage)
    while logs.archive_one(factory, storage):
        pass


def test_partial_can_resume_once_with_explicit_budget(factory, job, monkeypatch):
    monkeypatch.setenv("FMA_MEMORY_MAX_CALLS", "1")
    seen = []

    def model(row, schema, prompt, data):
        seen.append(data["events"][0]["event_id"])
        return {"candidates": [], "reason": "原始资料"}

    for _ in range(2):
        assert worker.run_one(factory, job.storage, model, job_id=job.id)
    with factory() as s:
        status = service.generation_status(s, job.workspace, job.actor)["jobs"][0]
        assert status["partial"] and status["chunks_completed"] == 1 and status["chunks_total"] == 2
        attempts = status["attempts"]
    for user, version, extra in [(uuid4(), attempts, 1), (job.actor, attempts - 1, 1),
                                 (job.actor, attempts, 2), (job.actor, attempts, 0)]:
        with factory() as s, pytest.raises(DomainError):
            service.retry(s, job.id, user, attempts=version, additional_calls=extra)
    for _ in range(2):
        with factory() as s:
            row = service.retry(s, job.id, job.actor, attempts=attempts, additional_calls=1)
            assert row.calls == 1 and len(row.progress["budget_extensions"]) == 1
            s.commit()
    assert worker.run_one(factory, job.storage, model, job_id=job.id)
    with factory() as s:
        row = s.get(MemoryGenerationJob, job.id)
        assert row.status == "skipped" and row.calls == 2 and len(set(seen)) == 2


@pytest.mark.parametrize("limit", ["calls", "bytes"])
def test_optional_comparison_reserves_all_remaining_chunks(factory, job, monkeypatch, limit):
    if limit == "bytes":
        monkeypatch.setenv("FMA_MEMORY_MAX_CALLS", "8")
        with factory() as s:
            row = s.get(MemoryGenerationJob, job.id)
            events, _ = worker.input_events(s, row, job.storage)
            size = sum(len(worker.encode({"events": batch, "latest_user_event_id": None,
                                          "context_incomplete": False})) for batch in worker.event_batches(events))
        monkeypatch.setenv("FMA_MEMORY_MAX_INPUT_BYTES", str(size))
    monkeypatch.setattr(service, "snapshot", lambda *_: "existing")
    monkeypatch.setattr(service.memory, "allowed_workspace", lambda *_: True)
    monkeypatch.setattr(service.memory, "semantic_lookup", lambda *_: [{"text": "不同经验"}])
    monkeypatch.setattr(worker.conflict, "identical", lambda *_: False)

    def model(row, schema, prompt, data):
        assert "events" in data
        return {"reason": "复盘", "candidates": [dict(kind="experience", text="核验报告期",
                conditions="跨期", situation="比较", action="对齐期间", outcome="避免错误",
                source_event_ids=[data["events"][0]["event_id"]], evidence_status="observed", confidence=.99)]}

    while worker.run_one(factory, job.storage, model, job_id=job.id):
        pass
    with factory() as s:
        row = s.get(MemoryGenerationJob, job.id)
        assert row.status == "completed" and row.calls == 2 and row.progress["cursor"] == 2
        assert row.progress["comparison_deferred"] == 2
        assert row.progress["dispositions"] == ["pending"]
