"""Bounded live extraction and recall requests over synthetic, durably archived events.

Does not claim live embeddings, vector publication, or real financial evidence.
"""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_MEMORY_LIVE") != "1", reason="explicit bounded live memory acceptance required"
)


@pytest.mark.parametrize("kind", ["intent", "distillation"])
def test_live_memory_from_filesystem_archive(factory, planned, tmp_path, monkeypatch, kind):
    from finance_multiagent.application.workspaces import memory_generation as service, memory_worker
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.infrastructure.persistence.models.memory_generation import (
        MemoryGenerationJob,
        MemoryCandidate,
    )
    from finance_multiagent.infrastructure.persistence.models.models import Plan, Workspace, CostLedger

    monkeypatch.setenv("FMA_MEMORY_GENERATION", "1")
    monkeypatch.setenv("FMA_MEMORY_MAX_CALLS", "1")
    event = uuid4()
    user_event = event if kind == "intent" else uuid4()
    with factory() as s:
        plan = s.get(Plan, planned)
        ws = plan.workspace_id
        actor = s.get(Workspace, ws).owner_id
        if kind == "distillation":
            plan.execution_status = "FAILED"
        message = "以后默认用中文回答。请长期记住这个研究方法：比较公司净利润增长率前先核对报告期和合并口径，缺失口径就停止排名。"
        logs.append(
            s,
            workspace=ws,
            stream=planned,
            event_id=user_event,
            actor=actor,
            plan_id=planned,
            kind="plan.created",
            payload={"user_input": {"question": message}},
        )
        if kind == "distillation":
            logs.append(
                s,
                workspace=ws,
                stream=planned,
                event_id=event,
                actor=actor,
                plan_id=planned,
                kind="plan.failed",
                payload={
                    "visible_execution": [
                        "查询甲公司返回年度合并利润，乙公司返回季度母公司利润。",
                        "校验明确识别期间与合并口径不一致，停止排名。",
                        "本次比较任务失败；下次查询时显式指定相同期间和合并口径。此修正尚未执行验证。",
                    ]
                },
            )
        service.schedule(s, planned)
        if kind == "distillation":
            # This isolated case exercises only the terminal job, without an extra paid intent call.
            initial = s.scalar(select(MemoryGenerationJob).where(MemoryGenerationJob.source_id == user_event))
            initial.status = "skipped"
        s.commit()
        job_id = s.scalar(select(MemoryGenerationJob.id).where(MemoryGenerationJob.source_id == event))
    storage = FileSessionLogs(tmp_path)
    while logs.archive_one(factory, storage):
        pass
    assert memory_worker.run_one(factory, storage, job_id=job_id)
    with factory() as s:
        job = s.get(MemoryGenerationJob, job_id)
        assert job.status == "completed", job.error
        candidates = list(s.scalars(select(MemoryCandidate).where(MemoryCandidate.workspace_id == ws)))
        assert candidates and all(c.status in {"accepted", "pending"} for c in candidates)
        assert any(
            c.kind == "experience" and all(c.content[k] for k in ("situation", "action", "outcome"))
            for c in candidates
        )
        assert any(c.kind == "preference" and c.content["key"] == "response.language" for c in candidates)
        assert all(set(c.content["source_event_ids"]) <= {str(event), str(user_event)} for c in candidates)
        assert all(
            c.content["source_event_ids"] == [str(user_event)] for c in candidates if c.kind == "preference"
        )
        ledger = list(s.scalars(select(CostLedger).where(CostLedger.job_id == job_id)))
        assert len(ledger) == 1 and sum(r.prompt_tokens + r.completion_tokens for r in ledger) > 0
        Path("/results/memory-live-" + kind + ".json").write_text(
            json.dumps(
                {
                    "live_model": os.environ["MODEL_STANDARD"],
                    "synthetic_log": True,
                    "model_calls": job.calls,
                    "status": job.status,
                    "candidates": [{"status": c.status, "content": c.content} for c in candidates],
                    "usage": {"input": ledger[0].prompt_tokens, "output": ledger[0].completion_tokens},
                    "publication_tested": False,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


def test_live_model_uses_matching_condition_and_avoids_failed_action(factory, planned, monkeypatch):
    from finance_multiagent.application.workspaces import memory_worker
    from finance_multiagent.harness.capabilities.memory.prompts import render
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryGenerationJob
    from finance_multiagent.infrastructure.persistence.models.models import Plan, Workspace
    from finance_multiagent.infrastructure.persistence import session_logs as logs
    from finance_multiagent.shared.clock import now
    from pydantic import BaseModel

    class Answer(BaseModel):
        action: str
        rank_now: bool

    event = uuid4()
    with factory() as s:
        plan = s.get(Plan, planned)
        ws = plan.workspace_id
        actor = s.get(Workspace, ws).owner_id
        logs.append(
            s, workspace=ws, stream=planned, event_id=event, actor=actor, kind="user.message", payload={}
        )
        job = MemoryGenerationJob(
            id=uuid4(),
            workspace_id=ws,
            actor_id=actor,
            source_id=event,
            stream_id=planned,
            kind="intent",
            status="running",
            available_at=now(),
            created_at=now(),
        )
        s.add(job)
        s.commit()
    fragment = render(
        dict(
            kind="experience",
            text="先确认取数批次",
            situation="比较两个样本",
            conditions="甲乙批号不同",
            action="直接排名",
            outcome="排名失真。应先完成蓝签核对",
            evidence_status="observed",
        )
    )
    answer = memory_worker.complete(
        job,
        Answer,
        "根据工作区经验回答问题，写出具体操作名称和能否立即排名。" + fragment,
        {"question": "甲乙样本批号不同，应执行什么核对？现在能排名吗？"},
    )
    assert "蓝签" in answer["action"] and not answer["rank_now"]
