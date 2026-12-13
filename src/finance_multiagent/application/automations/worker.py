"""Reconcile scheduled runs with durable chat and research state."""
import logging

from sqlalchemy import select

from finance_multiagent.application.automations.runs import OPEN, authorized
from finance_multiagent.application.operations.release import permit_work
from finance_multiagent.infrastructure.events.outbox import enqueue
from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun, ScheduledTask
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.application.automations.verification import verify, incomplete
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.ids import encode_id


def outcome(session, turn):
    snapshot = session.scalar(select(ScheduledRun.outcome_json).where(
        ScheduledRun.turn_id == turn.id, ScheduledRun.workspace_id == turn.workspace_id,
        ScheduledRun.thread_id == turn.thread_id))
    return _decision(session, turn, snapshot).status


def _decision(session, turn, snapshot):
    try:
        return verify(session, turn, snapshot or {})
    except DomainError as exc:
        if exc.code not in {"source_authorization_required", "provenance_incomplete",
                            "input_fingerprint_mismatch", "not_found"}:
            raise
        return incomplete("evidence_unavailable", "执行凭据已失效或当前无权读取")


def reconcile(session, after=None, limit=32):
    if not permit_work(session):
        return None
    stmt = select(ScheduledRun, Turn).join(Turn, Turn.id == ScheduledRun.turn_id).where(
        ScheduledRun.status.in_(OPEN), ScheduledRun.workspace_id == Turn.workspace_id,
        ScheduledRun.thread_id == Turn.thread_id)
    if after:
        stmt = stmt.where(ScheduledRun.id > after)
    # Resolve potentially offloaded evidence before taking scheduler locks. Another
    # worker can win the terminal write while we read, so recheck OPEN under lock.
    rows = session.execute(stmt.order_by(ScheduledRun.id).limit(limit)).all()
    decisions = [(run.id, turn.id, turn.status, _decision(session, turn, run.outcome_json)) for run, turn in rows]
    for ident, turn_id, previous, verdict in decisions:
        pair = session.execute(select(ScheduledTask, ScheduledRun).join(
            ScheduledRun, ScheduledTask.id == ScheduledRun.scheduled_task_id).where(
            ScheduledRun.id == ident, ScheduledRun.turn_id == turn_id, ScheduledRun.status.in_(OPEN),
            ScheduledRun.workspace_id == ScheduledTask.workspace_id
        ).with_for_update(skip_locked=True).execution_options(populate_existing=True)).first()
        if not pair:
            continue
        row, run = pair
        turn = session.get(Turn, turn_id, populate_existing=True)
        if turn.status != previous:
            continue
        run.started_at = run.started_at or turn.started_at
        run.status = verdict.status
        if row.last_run_id == run.id:
            row.last_run_status = run.status
        if run.status in OPEN:
            continue
        run.ended_at = now()
        if run.status == "failed":
            verdict.code = "execution_failed"
            verdict.reason = turn.error or "关联研究执行失败"
        run.error_code, run.error_message = verdict.code, verdict.reason or None
        run.outcome_json = {**(run.outcome_json or {}), **verdict.public()}
        if run.status == "cancelled" or not authorized(session, row):
            continue
        title = {"succeeded": "定时任务已完成", "incomplete": "定时任务未完成", "failed": "定时任务执行失败"}
        href = f"#/workspace/{encode_id('ws', row.workspace_id)}?thread={encode_id('th', run.thread_id)}"
        enqueue(session, "notification.create", {
            "user_id": row.owner_id, "tone": "ok" if run.status == "succeeded" else "warn",
            "title": title[run.status],
            "body": run.task_snapshot["name"] + (" · " + verdict.reason if run.status == "incomplete" else ""),
            "href": href,
        }, identity=run.id)
    return rows[-1][0].id if len(rows) == limit else None


def serve(stopping):
    cursor = None
    while not stopping.is_set():
        try:
            with session_factory().begin() as session:
                cursor = reconcile(session, cursor)
        except Exception:
            logging.getLogger(__name__).exception("Scheduled run reconciliation failed")
            cursor = None
        stopping.wait(0.1 if cursor else 2)
