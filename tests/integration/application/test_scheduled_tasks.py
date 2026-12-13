"""Real scheduled thread, turn, event, outbox and row locks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.application.automations import runs, service, worker
from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun, ScheduledTask
from finance_multiagent.infrastructure.persistence.models.models import Plan, Thread, Turn, User
from finance_multiagent.infrastructure.persistence.models.notifications import Notification
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id, decode_id

pytestmark = pytest.mark.skipif(os.getenv("FMA_REVIEW_TEST") != "1", reason="isolated database")


@pytest.fixture
def task(factory, planned):
    with factory() as s:
        plan = s.get(Plan, planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        data = dict(workspace_id=encode_id("ws", plan.workspace_id), name="每日研究",
                    instructions="研究行业变化", schedule_type="daily", schedule_config={"time":"09:00"})
        key = str(uuid4())
        try:
            task = service.create(s, data, idempotency_key=key)
            assert service.create(s, data, idempotency_key=key)["id"] == task["id"]
            s.rollback()
            yield task
        finally:
            s.rollback()
            row = s.get(ScheduledTask, decode_id("au", task["id"]))
            if row and not row.deleted_at:
                service.remove(s, task["id"], str(row.version))
            actor_id.reset(marker)


def test_concurrent_dispatch_skip_pause(factory, task):
    with factory() as s:
        row = service.permitted(s, task["id"])
        stamp = row.next_run_at + timedelta(days=3)
        ident = row.id

    def dispatch(at):
        with factory() as s:
            return runs.dispatch_due(s, stamp=at)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(dispatch, [stamp, stamp]))
    with factory() as s:
        run, = s.scalars(select(ScheduledRun).where(ScheduledRun.scheduled_task_id == ident))
        assert run.scheduled_at == stamp
        turn = s.get(Turn, run.turn_id)
        assert turn.input_json["content"] == task["instructions"]
        assert turn.input_json["initiator_id"] == str(actor_id.get())
        assert s.get(Thread, run.thread_id).metadata_json["scheduled_task_id"] == task["id"]
        dispatch(stamp + timedelta(days=1))
        assert s.get(ScheduledTask, ident).run_count == 1
        assert set(s.scalars(select(ScheduledRun.status).where(ScheduledRun.scheduled_task_id == ident))) == {"skipped", "queued"}
        service.change(s, task["id"], {"status":"paused"}, "1")
        assert turn.status == "cancelled"
        with pytest.raises(DomainError, match="资源已被更新"):
            service.change(s, task["id"], {"name":"过时"}, "1")


def test_manual_retry_notification_history(factory, task):
    with factory() as s:
        result = runs.manual(s, task["id"], "now")
        assert result == runs.manual(s, task["id"], "now")
        assert result["thread_id"] and result["turn_id"]
        with pytest.raises(DomainError):
            runs.manual(s, task["id"], "again")
        turn = s.get(Turn, decode_id("tu", result["turn_id"]))
        turn.status, turn.ended_at = "succeeded", now()
        turn.answer_json = {"content": "行业变化受需求与成本影响。"}
        run = s.get(ScheduledRun, decode_id("job", result["id"]))
        run.outcome_json = {**run.outcome_json, "declaration": {"completion": "complete", "objectives": [
            {"requirement": task["instructions"], "evidence": "answer", "fulfilled": True}]}}
        s.commit()
        for _ in range(2):
            worker.reconcile(s)
            s.commit()
        notice = s.get(Notification, decode_id("job", result["id"]))
        assert result["thread_id"] in notice.href
        second = runs.manual(s, task["id"], "again")
        assert second["thread_id"] != result["thread_id"]
        assert service.permitted(s, task["id"]).run_count == 0
        service.remove(s, task["id"], "1")
        assert service.get_run(s, task["id"], result["id"])["status"] == "succeeded"
        assert s.get(Thread, turn.thread_id)


def test_rollback_no_orphan(factory, task, monkeypatch):
    def fail(*args):
        raise RuntimeError("turn failed")
    monkeypatch.setattr(runs.chat, "stage_first_turn", fail)
    with factory() as s:
        with pytest.raises(RuntimeError):
            runs.manual(s, task["id"], "now")
        s.rollback()
        assert not s.scalar(select(Thread.id).where(Thread.metadata_json["scheduled_task_id"].astext == task["id"]))


def test_count_no_replay(factory, task):
    with factory() as s:
        service.change(s, task["id"], {"end_type":"count", "max_runs":1}, "1")
        row = service.permitted(s, task["id"])
        runs.dispatch_due(s, row.next_run_at)
        assert row.status == "completed" and row.run_count == 1 and row.next_run_at is None


def test_waiting_plan_excludes_followups(factory, task, planned):
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    with factory() as s:
        result = runs.manual(s, task["id"], "plan")
        turn = s.get(Turn, decode_id("tu", result["turn_id"]))
        turn.status, turn.ended_at = "succeeded", now()
        plan = s.get(Plan, planned)
        plan.origin_thread_id, plan.execution_status = turn.thread_id, "WAITING"
        event = s.scalar(select(PlanEvent).where(PlanEvent.plan_id == planned, PlanEvent.type == "plan.created"))
        event.payload = {**event.payload, "origin_turn_id":result["turn_id"]}
        s.flush()
        assert worker.outcome(s, turn) == "waiting"
        plan.execution_status = "FAILED"
        s.flush()
        assert worker.outcome(s, turn) == "failed"
        event.payload = {**event.payload, "origin_turn_id":encode_id("tu", uuid4())}
        s.flush()
        assert worker.outcome(s, turn) == "incomplete"
        s.rollback()


def test_draft_confirmation_and_scoping(factory, task):
    with factory() as s:
        draft = service.create(s, dict(workspace_id=task["workspace_id"], name="单次任务", status="draft",
            instructions="只执行一次", schedule_type="once",
            schedule_config={"time":"09:00","date":str((now()+timedelta(days=2)).date())}))
        assert not draft["next_run_at"]
        with pytest.raises(DomainError):
            runs.manual(s, draft["id"], "test")
        active = service.change(s, draft["id"], {"status":"active"}, "1")
        assert active["next_run_at"]
        stranger = User(id=uuid4(), email=f"{uuid4()}@test.invalid", display_name="访客",
                        password_hash="unused", role="member", status="active")
        s.add(stranger)
        s.flush()
        marker = actor_id.set(stranger.id)
        try:
            with pytest.raises(DomainError):
                service.permitted(s, draft["id"])
            with pytest.raises(DomainError):
                runs.manual(s, draft["id"], "test")
        finally:
            actor_id.reset(marker)
            s.rollback()
        service.remove(s, draft["id"], "2")


def test_maintenance_lock_protects_files(factory, tmp_path, monkeypatch):
    from finance_multiagent.application.operations import retention
    from finance_multiagent.infrastructure.events import logging as logs
    from sqlalchemy import text
    monkeypatch.setattr(logs, "DIRECTORY", tmp_path)
    old = tmp_path / "api-2020-01-01.log"
    transcript = tmp_path / "session.jsonl"
    old.touch()
    transcript.touch()
    with factory.begin() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(98342176)"))
        retention.maintain()
        assert old.exists()
    retention.maintain()
    assert not old.exists() and transcript.exists()


def test_no_proof_is_incomplete_and_next_run_allowed(factory, task):
    with factory() as s:
        result = runs.manual(s, task["id"], "unverified")
        turn = s.get(Turn, decode_id("tu", result["turn_id"]))
        turn.status, turn.ended_at = "succeeded", now()
        turn.answer_json = {"content": "没有取得所需数据。"}
        s.commit()
        for _ in range(2):
            worker.reconcile(s)
            s.commit()
        view = service.get_run(s, task["id"], result["id"])
        assert view["status"] == "incomplete"
        assert view["error"] and view["outcome"]["reason"] == view["error"]
        notice = s.get(Notification, decode_id("job", result["id"]))
        assert notice.title == "定时任务未完成" and view["error"] in notice.body
        assert runs.manual(s, task["id"], "next")["thread_id"] != result["thread_id"]


@pytest.mark.parametrize("case,expected", [
    ("same", "succeeded"), ("wrong_date", "incomplete"), ("other_turn", "incomplete"),
    ("empty", "incomplete"), ("partial", "incomplete"), ("missing_calculation", "incomplete"),
])
def test_scheduled_receipt_scope_and_multigoal(factory, task, case, expected):
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    with factory() as s:
        instructions = "查询600519.SH在2025-12-31收盘价"
        if case == "missing_calculation":
            instructions += "，并计算差值"
        service.change(s, task["id"], {"instructions": instructions}, "1")
        result = runs.manual(s, task["id"], "proof")
        turn = s.get(Turn, decode_id("tu", result["turn_id"]))
        run = s.get(ScheduledRun, decode_id("job", result["id"]))
        turn.status, turn.ended_at = "succeeded", now()
        turn.answer_json = {"content": "2025-12-31 收盘价 10 元"}
        # Even an asserted answer-only completion cannot remove the data obligation.
        run.outcome_json = {**run.outcome_json, "declaration": {
            "completion": "partial" if case == "partial" else "complete",
            "objectives": [{"requirement": instructions, "evidence": "answer", "fulfilled": True}]}}
        price = "收盘价[20251230]" if case == "wrong_date" else "收盘价[20251231]"
        s.add(ProvenanceRecord(id=uuid4(), workspace_id=turn.workspace_id,
            turn_id=None if case == "other_turn" else turn.id, status="ok", agent="leader",
            source="iwencai", tool="iwencai::query_market_data", created_at=now(),
            raw_result={"datas": [] if case == "empty" else [{"股票代码":"600519.SH", price:10}]}))
        s.commit()

        def reconcile():
            with factory.begin() as session:
                worker.reconcile(session)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: reconcile(), range(2)))
        s.expire_all()
        assert run.status == expected
        assert run.outcome_json["status"] == expected
        notice = s.get(Notification, run.id)
        assert notice.title == ("定时任务已完成" if expected == "succeeded" else "定时任务未完成")
        assert service.get_run(s, task["id"], result["id"])["outcome"].keys() == {"status", "reason", "evidence_refs"}


def test_structured_declaration_stays_private(factory, task, monkeypatch):
    from finance_multiagent.application.conversations import runner
    from finance_multiagent.application.automations.objectives import ScheduledAnswer
    import json
    def reply(**kwargs):
        assert kwargs["output_schema"] is ScheduledAnswer
        return json.dumps({"answer":"已回复", "completion":"complete", "objectives":[
            {"requirement":task["instructions"], "fulfilled":True, "evidence":"answer"}]}), {}, None
    monkeypatch.setattr(runner, "run_agent", reply)
    monkeypatch.setattr(runner, "require_tier", lambda _: None)
    with factory() as s:
        result = runs.manual(s, task["id"], "structured")
        tid = decode_id("tu", result["turn_id"])
        token = uuid4()
        assert runner.claim_turn(s, tid, token)
        runner.execute_turn(s, tid, token)
        turn = s.get(Turn, tid)
        assert turn.answer_json["content"] == "已回复"
        assert "declaration" not in turn.answer_json
        worker.reconcile(s)
        s.commit()
        assert service.get_run(s, task["id"], result["id"])["status"] == "succeeded"


def test_verified_research_delivery_does_not_require_chat_declaration(factory, task, planned):
    from finance_multiagent.application.delivery.results import review
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.application.research import root_state
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent

    with factory() as s:
        result = runs.manual(s, task["id"], "linked")
        turn = s.get(Turn, decode_id("tu", result["turn_id"]))
        turn.status, turn.ended_at = "succeeded", now()
        turn.answer_json = {"content": "已受理", "research_plan_id": encode_id("pl", planned)}
        plan = s.get(Plan, planned)
        plan.origin_thread_id = turn.thread_id
        event = s.scalar(select(PlanEvent).where(PlanEvent.plan_id == planned, PlanEvent.type == "plan.created"))
        event.payload = {**event.payload, "origin_turn_id":result["turn_id"]}
        owner = root_state.claim(s, planned)
        s.commit()
        assert worker.outcome(s, turn) == "running"
        plan, run = root_state.guard(s, owner)
        review.start_review(s, owner, plan, run, ResultBody(summary="行业变化与供需和竞争格局相关。"))
        s.commit()
        worker.reconcile(s)
        s.commit()
        view = service.get_run(s, task["id"], result["id"])
        assert view["status"] == "succeeded"
        assert encode_id("pl", planned) in view["outcome"]["evidence_refs"]
        assert any(ref.startswith("rv_") for ref in view["outcome"]["evidence_refs"])
