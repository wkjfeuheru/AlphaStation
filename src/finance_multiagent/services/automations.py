from sqlalchemy import select, update

from finance_multiagent.api.present import iso
from finance_multiagent.db.automation import Automation, AutomationJob
from finance_multiagent.db.models import Workspace
from ..core.ids import encode_id, new_uuid
from finance_multiagent.services.access import current_user, owned_workspace, parse_id, workspace_scope
from finance_multiagent.services.audit import record
from finance_multiagent.services.automation_schedule import ticks
from ..core.clock import now
from finance_multiagent.services.idempotency import find_receipt, save_receipt
from finance_multiagent.services.task_graph import digest, require
from finance_multiagent.services.workspaces import _require_match

KINDS = {"daily_news", "close_summary", "price_alert", "important_news"}
STATUSES = {"draft", "active", "paused"}
FIELDS = {"name", "kind", "instructions", "rule", "schedule_cron", "timezone", "status"}


def view(row):
    return {
        "id": encode_id("au", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "name": row.name, "kind": row.kind, "status": row.status, "version": row.version,
        "timezone": row.timezone, "schedule_cron": row.schedule_cron, "rule": row.rule,
        "instructions": row.instructions, "owner_id": encode_id("us", row.owner_id),
        "audience": encode_id("us", row.owner_id),
        "last_run_id": encode_id("job", row.last_run_id) if row.last_run_id else None,
        "last_run_at": iso(row.last_run_at), "last_run_status": row.last_run_status,
        "next_run_at": iso(row.next_run_at), "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
    }


def run_view(job):
    frozen = job.input_json
    return {
        "id": encode_id("job", job.id), "automation_id": encode_id("au", job.automation_id),
        "workspace_id": encode_id("ws", job.workspace_id), "name": frozen["name"], "kind": frozen["kind"],
        "rule_version": frozen["version"], "trigger": frozen["trigger"], "status": job.status,
        "result": job.result_json, "error": job.error, "scheduled_at": iso(job.scheduled_at),
        "started_at": iso(job.started_at), "ended_at": iso(job.ended_at),
        "created_at": iso(job.created_at), "attempts": job.attempts,
    }


def permitted(session, public, *, lock=False, include_deleted=False):
    stmt = select(Automation).join(Workspace, Workspace.id == Automation.workspace_id).where(
        Automation.id == parse_id("au", public), workspace_scope(current_user(session)),
    )
    if not include_deleted:
        stmt = stmt.where(Automation.deleted_at.is_(None))
    if lock:
        stmt = stmt.with_for_update(of=Automation).execution_options(populate_existing=True)
    row = session.scalar(stmt)
    require(row, "not_found", "定时任务不存在")
    return row


def query(session, workspace_id, status, search):
    user = current_user(session)
    stmt = select(Automation).join(Workspace, Workspace.id == Automation.workspace_id).where(
        Automation.deleted_at.is_(None), workspace_scope(user),
    )
    if workspace_id:
        ws = owned_workspace(session, user, workspace_id)
        stmt = stmt.where(Automation.workspace_id == ws.id)
    if status:
        require(status in STATUSES, "invalid_argument", "定时任务状态无效")
        stmt = stmt.where(Automation.status == status)
    if search:
        require(len(search) <= 256, "invalid_argument", "任务名称查询过长")
        stmt = stmt.where(Automation.name.icontains(search.strip(), autoescape=True))
    return stmt


def _text(value, maximum, label, optional=False):
    require(isinstance(value, str) and (optional or value.strip()) and len(value) <= maximum,
            "invalid_argument", f"{label}长度或格式无效")
    return value.strip()


def _configure(session, row, data, stamp):
    from finance_multiagent.services.automation_rules import validate_rule

    require(set(data) <= FIELDS, "invalid_argument", "存在不支持的定时任务字段")
    name = _text(data.get("name", row.name), 160, "名称")
    kind = data.get("kind", row.kind)
    status = data.get("status", row.status)
    require(isinstance(kind, str) and kind in KINDS, "invalid_argument", "定时任务类型无效")
    require(isinstance(status, str) and status in STATUSES, "invalid_argument", "定时任务状态无效")
    expr = _text(data.get("schedule_cron", row.schedule_cron), 128, "cron")
    zone = _text(data.get("timezone", row.timezone), 80, "时区")
    _, following = ticks(expr, zone, stamp)
    instructions = _text(data.get("instructions", row.instructions), 10000, "推送说明", optional=True)
    rule = data.get("rule", row.rule)
    require(isinstance(rule, dict), "invalid_argument", "rule 必须是对象")
    rule = validate_rule(session, row.workspace_id, kind, rule, active=status == "active")
    if row.kind != kind or row.rule != rule:
        row.state = {"revision": row.version + 1, "value": {}}
    if status != "active":
        row.next_run_at = None
    elif row.status != status or row.next_run_at is None or (row.schedule_cron, row.timezone) != (expr, zone):
        row.next_run_at = following
    row.name, row.kind, row.status = name, kind, status
    row.rule, row.instructions, row.timezone, row.schedule_cron = rule, instructions, zone, expr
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
    row = Automation(id=new_uuid(), workspace_id=ws.id, owner_id=ws.owner_id, status="draft",
                     instructions="", rule={}, state={}, version=1, created_at=stamp, timezone="Asia/Shanghai")
    _configure(session, row, data, stamp)
    session.add(row)
    body = view(row)
    if idempotency_key is not None:
        save_receipt(session, actor, path, key, fingerprint, 201, body, durable=True)
    _audit(session, row, user, "create", request_id)
    session.commit()
    return body


def _cancel_waiting(session, row, stamp):
    cancelled = session.execute(update(AutomationJob).where(
        AutomationJob.automation_id == row.id, AutomationJob.status == "queued",
    ).values(status="cancelled", ended_at=stamp).returning(AutomationJob.id)).scalars().all()
    if row.last_run_id in cancelled:
        row.last_run_status = "cancelled"


def change(session, public, data, match, request_id=None):
    row = permitted(session, public, lock=True)
    _require_match(row, match)
    require(session.get(Workspace, row.workspace_id).status == "active", "forbidden", "工作区已归档")
    require(bool(data), "invalid_argument", "请选择需要更新的字段")
    stamp = now()
    _configure(session, row, data, stamp)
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
    job = session.get(AutomationJob, parse_id("job", run_public))
    require(job and job.automation_id == row.id, "not_found", "该任务运行记录不存在")
    return run_view(job)

