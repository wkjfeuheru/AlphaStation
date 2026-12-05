"""Dispatch and settle automation jobs under the parent row lock."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import exists, or_, select, update

from finance_multiagent.db.automation import Automation, AutomationJob
from finance_multiagent.db.models import Workspace
from ..core.ids import encode_id, new_uuid
from finance_multiagent.services import automations
from finance_multiagent.services.automation_schedule import ticks
from ..core.clock import now
from finance_multiagent.services.outbox import enqueue
from finance_multiagent.services.release_control import admits_new, permit_work, require_admission
from finance_multiagent.services.task_graph import digest, require

STREAM = "job:automation"
LEASE = timedelta(seconds=60)


@dataclass(frozen=True)
class Claim:
    id: UUID
    token: UUID
    workspace_id: UUID
    owner_id: UUID
    scheduled_at: datetime
    spec: dict
    state: dict


def _enqueue(session, row, at, trigger, key):
    frozen = dict(name=row.name, version=row.version, kind=row.kind, rule=row.rule, timezone=row.timezone,
                  instructions=row.instructions, trigger=trigger, state=row.state)
    job = AutomationJob(id=new_uuid(), workspace_id=row.workspace_id, automation_id=row.id, kind="automation",
                        input_json=frozen, input_hash=digest(frozen), idempotency_key=key, scheduled_at=at,
                        attempts=0, max_attempts=3, status="queued", created_at=now())
    session.add(job)
    row.last_run_id, row.last_run_status, row.last_run_at = job.id, job.status, job.created_at
    enqueue(session, "automation.dispatch", {"job_id": str(job.id)})
    return job


def _open_run(parent_id):
    return exists().where(AutomationJob.automation_id == parent_id, AutomationJob.status.in_(("queued", "running")))


def dispatch_due(session, stamp=None, limit=32):
    if not admits_new(session):
        return 0
    stamp = stamp or now()
    rows = list(session.scalars(select(Automation).join(Workspace, Workspace.id == Automation.workspace_id).where(
        Workspace.status == "active", Automation.deleted_at.is_(None), Automation.status == "active",
        Automation.next_run_at <= stamp, ~_open_run(Automation.id),
    ).order_by(Automation.next_run_at, Automation.id).limit(limit).with_for_update(skip_locked=True, of=Automation)))
    for row in rows:
        latest, row.next_run_at = ticks(row.schedule_cron, row.timezone, stamp)
        key = f"{row.id}:cron:{latest.isoformat()}"
        # Editing the schedule can make two revisions refer to the same absolute minute.
        if not session.scalar(select(AutomationJob.id).where(AutomationJob.automation_id == row.id,
                                                             AutomationJob.idempotency_key == key)):
            _enqueue(session, row, latest, "scheduled", key)
    session.commit()
    return len(rows)


def manual(session, public, key):
    from finance_multiagent.services.automation_rules import validate_rule

    require(isinstance(key, str) and 0 < len(key.strip()) <= 256, "invalid_argument", "立即运行需要幂等键")
    row = automations.permitted(session, public, lock=True)
    identity = f"{row.id}:manual:{digest(key.strip())}"
    existing = session.scalar(select(AutomationJob).where(AutomationJob.automation_id == row.id,
                                                          AutomationJob.idempotency_key == identity))
    if existing:
        return automations.run_view(existing)
    require_admission(session)
    require(session.get(Workspace, row.workspace_id).status == "active", "forbidden", "工作区已归档")
    require(row.status in ("active", "paused"), "conflict", "请先确认并启用草稿")
    require(not session.scalar(select(_open_run(row.id))), "conflict", "该定时任务已有运行在等待或执行")
    validate_rule(session, row.workspace_id, row.kind, row.rule, active=True)
    job = _enqueue(session, row, now(), "manual", identity)
    session.commit()
    return automations.run_view(job)


def _locked_run(session, ident):
    parent = session.scalar(select(AutomationJob.automation_id).where(AutomationJob.id == ident))
    if parent is None:
        return None, None
    row = session.get(Automation, parent, with_for_update=True, populate_existing=True)
    job = session.get(AutomationJob, ident, with_for_update=True, populate_existing=True)
    return row, job


def _end(row, job, status, stamp):
    job.status, job.ended_at = status, stamp
    job.lease_token = job.lease_expires_at = None
    row.last_run_status = status


def claim(session, ident, token):
    if not permit_work(session):
        return None
    row, job = _locked_run(session, ident)
    stamp = now()
    if not job or job.status not in ("queued", "running"):
        session.rollback()
        return None
    if job.status == "running" and job.lease_expires_at > stamp:
        session.rollback()
        return None
    allowed_paused = row.status == "paused" and job.input_json["trigger"] == "manual"
    if row.deleted_at or (row.status != "active" and not allowed_paused) or session.get(Workspace, row.workspace_id).status != "active":
        _end(row, job, "cancelled", stamp)
        session.commit()
        return None
    if job.attempts >= job.max_attempts:
        _end(row, job, "failed", stamp)
        job.error = "执行实例失联，已达到接管次数上限"
        session.commit()
        return None
    job.attempts += 1
    job.status = row.last_run_status = "running"
    job.lease_token, job.heartbeat_at, job.lease_expires_at = token, stamp, stamp + LEASE
    job.started_at = job.started_at or stamp
    lease = Claim(job.id, token, row.workspace_id, row.owner_id, job.scheduled_at, job.input_json, job.input_json["state"].get("value", {}))
    session.commit()
    return lease


def renew(session, lease):
    stamp = now()
    count = session.execute(update(AutomationJob).where(
        AutomationJob.id == lease.id, AutomationJob.status == "running", AutomationJob.lease_token == lease.token,
        AutomationJob.lease_expires_at > stamp,
    ).values(lease_expires_at=stamp + LEASE, heartbeat_at=stamp)).rowcount
    session.commit()
    return bool(count)


def finish(session, lease, result, state, notify, *, error=None):
    row, job = _locked_run(session, lease.id)
    stamp = now()
    if not job or job.status != "running" or job.lease_token != lease.token or job.lease_expires_at <= stamp:
        session.rollback()
        return False
    _end(row, job, "failed" if error else "succeeded", stamp)
    job.result_json, job.error = result, error
    revision = lease.spec["state"].get("revision", 1)
    if not error and row.state.get("revision", 1) == revision:
        row.state = {"revision": revision, "value": state}
    if notify and not error:
        href = f"#/automations/{encode_id('au', row.id)}?run={encode_id('job', job.id)}"
        enqueue(session, "notification.create", {"user_id": row.owner_id, "tone": "info",
                "title": result["title"], "body": result["body"], "href": href}, identity=job.id)
    session.commit()
    return True


def recoverable(session, limit=32):
    # PostgreSQL also recovers a missing Redis message or a worker lost after acknowledgment.
    return list(session.scalars(select(AutomationJob.id).where(
        AutomationJob.kind == "automation", or_(
            AutomationJob.status == "queued",
            (AutomationJob.status == "running") & (AutomationJob.lease_expires_at <= now())
        ),
    ).order_by(AutomationJob.created_at, AutomationJob.id).limit(limit)))

