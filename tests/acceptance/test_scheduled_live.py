"""Opt-in live model check for real scheduled conversation and completion notification."""
import os
from uuid import UUID, uuid4

import pytest

pytestmark = pytest.mark.skipif(os.getenv("FMA_SCHEDULED_LIVE") != "1", reason="explicit live model required")


def test_live_scheduled_answer(factory, planned):
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.automations import runs, service, worker
    from finance_multiagent.application.conversations import runner
    from finance_multiagent.infrastructure.persistence.models.models import Plan, Turn
    from finance_multiagent.infrastructure.persistence.models.notifications import Notification
    from finance_multiagent.shared.ids import encode_id, decode_id
    with factory() as session:
        plan = session.get(Plan, planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            task = service.create(session, dict(workspace_id=encode_id("ws", plan.workspace_id),
                name="定时问答验收", instructions="用一句话解释什么是股票分红，不要调用工具。",
                schedule_type="daily", schedule_config={"time":"09:00"}), idempotency_key=str(uuid4()))
            result = runs.manual(session, task["id"], str(uuid4()))
            tid = decode_id("tu", result["turn_id"])
            token = uuid4()
            assert runner.claim_turn(session, tid, token)
            runner.execute_turn(session, tid, token)
            turn = session.get(Turn, tid)
            assert turn.status=="succeeded", turn.status
            assert (turn.answer_json or {}).get("content")
            worker.reconcile(session)
            session.commit()
            view = service.get_run(session,task["id"],result["id"])
            assert view["status"]=="succeeded", view.get("outcome")
            from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun
            from sqlalchemy import select
            run = session.scalar(select(ScheduledRun).where(ScheduledRun.turn_id==tid))
            assert session.get(Notification,run.id)
        finally:
            actor_id.reset(marker)
