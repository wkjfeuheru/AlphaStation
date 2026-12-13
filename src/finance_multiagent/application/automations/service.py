from sqlalchemy import select

from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.automation import ScheduledTask
from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.accounts.access import workspace_scope
from finance_multiagent.application.operations.audit import record
from finance_multiagent.application.automations.schedule import occurrences
from finance_multiagent.application.automations.schemas import parse_spec
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.persistence.idempotency import find_receipt
from finance_multiagent.infrastructure.persistence.idempotency import save_receipt
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest
from finance_multiagent.application.workspaces.service import _require_match

STATUSES = {"draft", "active", "paused", "completed"}


def spec(row):
    return dict(name=row.name, instructions=row.instructions, schedule_type=row.schedule_type,
                schedule_config=row.schedule_config, timezone=row.timezone, end_type=row.end_type,
                end_date=iso(row.end_at)[:10] if row.end_at else None, max_runs=row.max_runs)


def view(row):
    return {
        **spec(row), "id": encode_id("au", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "status": row.status, "version": row.version, "run_count": row.run_count,
        "owner_id": encode_id("us", row.owner_id),
        "last_run_id": encode_id("job", row.last_run_id) if row.last_run_id else None,
        "last_run_at": iso(row.last_run_at), "last_run_status": row.last_run_status,
        "next_run_at": iso(row.next_run_at), "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
    }


def run_view(job):
    outcome = job.outcome_json or {}
    return {
        "outcome": ({k: outcome[k] for k in ("status", "reason", "evidence_refs")}
                    if "status" in outcome else None),
        "id": encode_id("job", job.id), "automation_id": encode_id("au", job.scheduled_task_id),
        "workspace_id": encode_id("ws", job.workspace_id), "task_snapshot": job.task_snapshot,
        "thread_id": encode_id("th", job.thread_id) if job.thread_id else None,
        "turn_id": encode_id("tu", job.turn_id) if job.turn_id else None,
        "trigger": job.trigger_type, "status": job.status, "error_code": job.error_code,
        "error": job.error_message, "scheduled_at": iso(job.scheduled_at),
        "started_at": iso(job.started_at), "ended_at": iso(job.ended_at), "created_at": iso(job.created_at),
    }


def permitted(session, public, *, lock=False, include_deleted=False):
    stmt = select(ScheduledTask).join(Workspace, Workspace.id == ScheduledTask.workspace_id).where(
        ScheduledTask.id == parse_id("au", public), workspace_scope(current_user(session)),
    )
    if not include_deleted:
        stmt = stmt.where(ScheduledTask.deleted_at.is_(None))
    if lock:
        stmt = stmt.where(ScheduledTask.owner_id == current_user(session).id).with_for_update(of=ScheduledTask).execution_options(populate_existing=True)
    row = session.scalar(stmt)
    require(row, "not_found", "定时任务不存在")
    return row


def query(session, workspace_id, status, search):
    user = current_user(session)
    stmt = select(ScheduledTask).join(Workspace, Workspace.id == ScheduledTask.workspace_id).where(
        ScheduledTask.deleted_at.is_(None), workspace_scope(user),
    )
    if workspace_id:
        ws = owned_workspace(session, user, workspace_id)
        stmt = stmt.where(ScheduledTask.workspace_id == ws.id)
    if status:
        require(status in STATUSES, "invalid_argument", "定时任务状态无效")
        stmt = stmt.where(ScheduledTask.status == status)
    if search:
        require(len(search) <= 256, "invalid_argument", "任务名称查询过长")
        stmt = stmt.where(ScheduledTask.name.icontains(search.strip(), autoescape=True))
    return stmt


def _text(value, maximum, label, optional=False):
    require(isinstance(value, str) and (optional or value.strip()) and len(value) <= maximum,
            "invalid_argument", f"{label}长度或格式无效")
    return value.strip()


def _configure(row, data, stamp, *, creating=False):
    status = data.pop("status", "active" if creating else row.status)
    require(isinstance(status, str) and status in {"draft", "active", "paused"},
            "invalid_argument", "任务状态无效")
    values = {} if creating else spec(row)
    if "end_type" in data:
        values.update(end_date=None, max_runs=None)
    config = parse_spec({**values, **data})
    for key, value in config.model_dump(exclude={"end_date"}).items():
        setattr(row, key, value)
    row.end_at = config.end_at()
    _, following = occurrences(row, stamp)
    require(following and (row.max_runs is None or row.max_runs > row.run_count),
            "invalid_argument", "没有可用的下一次执行时间或次数")
    row.status = status
    row.next_run_at = following if status == "active" else None
    row.updated_at = stamp


def _audit(session, row, user, action, request_id):
    record(session, workspace_id=row.workspace_id, actor=user, action=f"automation.{action}",
           target_type="automation", target_id=row.id, detail={"version": row.version}, request_id=request_id)


def create(session, payload, *, idempotency_key=None, request_id=None):
    user = current_user(session)
    data = dict(payload)
    ws = owned_workspace(session, user, data.pop("workspace_id", None), for_update=True)
    require(ws.status == "active", "forbidden", "已归档工作区不能创建定时任务")
    path = "/api/v1/automations"
    actor = encode_id("us", user.id)
    fingerprint = digest(payload).removeprefix("sha256:")
    if idempotency_key is not None:
        key = _text(idempotency_key, 256, "幂等键")
        previous = find_receipt(session, actor, path, key, fingerprint, durable=True)
        if previous:
            return previous.response_json
    stamp = now()
    row = ScheduledTask(id=new_uuid(), workspace_id=ws.id, owner_id=user.id,
                        version=1, created_at=stamp, run_count=0)
    _configure(row, data, stamp, creating=True)
    session.add(row)
    body = view(row)
    if idempotency_key is not None:
        save_receipt(session, actor, path, key, fingerprint, 201, body, durable=True)
    _audit(session, row, user, "create", request_id)
    session.commit()
    return body


def _cancel_waiting(session, row, stamp):
    from finance_multiagent.application.automations.runs import cancel_queued
    cancel_queued(session, row, stamp)


def change(session, public, data, match, request_id=None):
    row = permitted(session, public, lock=True)
    _require_match(row, match)
    require(session.get(Workspace, row.workspace_id).status == "active", "forbidden", "工作区已归档")
    require(bool(data), "invalid_argument", "请选择需要更新的字段")
    stamp = now()
    _configure(row, dict(data), stamp)
    if row.status != "active":
        _cancel_waiting(session, row, stamp)
    row.version += 1
    _audit(session, row, current_user(session), "update", request_id)
    session.commit()
    return view(row)


def remove(session, public, match, request_id=None):
    row = permitted(session, public, lock=True)
    _require_match(row, match)
    stamp = now()
    row.deleted_at = row.updated_at = stamp
    row.next_run_at = None
    row.version += 1
    _cancel_waiting(session, row, stamp)
    _audit(session, row, current_user(session), "delete", request_id)
    session.commit()


def get_run(session, public, run_public):
    row = permitted(session, public, include_deleted=True)
    job = session.get(ScheduledRun, parse_id("job", run_public))
    require(job and job.scheduled_task_id == row.id, "not_found", "该任务运行记录不存在")
    return run_view(job)

