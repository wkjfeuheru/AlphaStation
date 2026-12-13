"""A scheduled occurrence and its first conversation turn commit together."""
from sqlalchemy import select

from finance_multiagent.application.accounts.access import can_access_workspace
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.application.automations import service
from finance_multiagent.application.automations.objectives import objectives
from finance_multiagent.application.automations.schedule import occurrences
from finance_multiagent.application.conversations import threads
from finance_multiagent.application.conversations import service as chat
from finance_multiagent.application.operations.release import admits_new, require_admission
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.persistence.models.automation import ScheduledTask, ScheduledRun
from finance_multiagent.infrastructure.persistence.models.models import Turn, User, Workspace
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import encode_id, new_uuid
from finance_multiagent.shared.serialization import SHANGHAI

OPEN = ("queued", "running", "waiting")


def authorized(session, row):
    owner = session.get(User, row.owner_id, populate_existing=True)
    ws = session.get(Workspace, row.workspace_id, populate_existing=True)
    return bool(owner and owner.status == "active" and ws and ws.status == "active"
                and can_access_workspace(owner, ws))


def _open(session, row):
    return session.scalar(select(ScheduledRun).where(
        ScheduledRun.scheduled_task_id == row.id, ScheduledRun.status.in_(OPEN)))


def _start(session, row, at, trigger, key, *, busy=False):
    stamp = now()
    run = ScheduledRun(id=new_uuid(), workspace_id=row.workspace_id, scheduled_task_id=row.id,
                       trigger_type=trigger, idempotency_key=key, scheduled_at=at, created_at=stamp,
                       task_snapshot={**service.spec(row), "version": row.version},
                       status="skipped" if busy else "queued")
    dispatch = None
    if busy:
        run.ended_at = stamp
        run.error_code, run.error_message = "previous_run_active", "上一轮尚未结束"
    else:
        run.outcome_json = {"goals": objectives(row.instructions)}
        marker = actor_id.set(row.owner_id)
        try:
            request_id = encode_id("req", run.id)
            thread = threads.stage_thread(session, {
                "workspace_id": encode_id("ws", row.workspace_id),
                "title": f"{row.name} · {at.astimezone(SHANGHAI):%Y-%m-%d %H:%M}",
            }, request_id, metadata={"scheduled_task_id": encode_id("au", row.id),
                                     "scheduled_run_id": encode_id("job", run.id)})
            turn, event = chat.stage_first_turn(session, thread, row.instructions, run.id, request_id)
            run.thread_id, run.turn_id = thread.id, turn.id
            dispatch = (thread.id, event, turn.id)
        finally:
            actor_id.reset(marker)
    session.add(run)
    row.last_run_at, row.last_run_id, row.last_run_status = stamp, run.id, run.status
    return run, dispatch


def dispatch_due(session, stamp=None, limit=32):
    if not admits_new(session):
        return 0
    stamp = stamp or now()
    rows = list(session.scalars(select(ScheduledTask).where(
        ScheduledTask.status == "active", ScheduledTask.deleted_at.is_(None),
        ScheduledTask.next_run_at <= stamp,
    ).order_by(ScheduledTask.next_run_at, ScheduledTask.id).limit(limit)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
    dispatches = []
    for row in rows:
        if not authorized(session, row):
            row.status, row.next_run_at = "paused", None
            row.version += 1
            continue
        if row.end_at and stamp > row.end_at:
            row.status, row.next_run_at = "completed", None
            row.version += 1
            continue
        latest, following = occurrences(row, stamp)
        busy = _open(session, row) is not None
        _, dispatch = _start(session, row, latest, "scheduled", f"scheduled:{latest.isoformat()}", busy=busy)
        if dispatch:
            dispatches.append(dispatch)
            row.run_count += 1
        row.next_run_at = following
        if following is None or (row.max_runs and row.run_count >= row.max_runs):
            row.status, row.next_run_at = "completed", None
            row.version += 1
    session.commit()
    for dispatch in dispatches:
        chat.dispatch_turn(*dispatch)
    return len(rows)


def manual(session, public, key):
    require(isinstance(key, str) and 0 < len(key.strip()) <= 256, "invalid_argument", "立即运行需要幂等键")
    row = service.permitted(session, public, lock=True)
    identity = "manual:" + key.strip()
    existing = session.scalar(select(ScheduledRun).where(
        ScheduledRun.scheduled_task_id == row.id, ScheduledRun.idempotency_key == identity))
    if existing:
        return service.run_view(existing)
    require_admission(session)
    require(authorized(session, row), "permission_denied", "用户或工作区不可用")
    require(row.status in ("active", "paused"), "conflict", "请先启用任务")
    require(not _open(session, row), "conflict", "上一轮尚未结束")
    run, dispatch = _start(session, row, now(), "manual", identity)
    session.flush()
    body = service.run_view(run)
    session.commit()
    chat.dispatch_turn(*dispatch)
    return body


def cancel_queued(session, row, stamp):
    run = _open(session, row)
    if not run or run.status != "queued":
        return
    lock_thread(session, run.thread_id)
    turn = session.get(Turn, run.turn_id, with_for_update=True, populate_existing=True)
    if turn.status == "queued" and not turn.started_at:
        chat.stage_cancellation(session, turn, encode_id("req", new_uuid()))
        run.status, run.ended_at = "cancelled", stamp
        if row.last_run_id == run.id:
            row.last_run_status = run.status
