"""Application commands and queries; caller supplies request metadata and transaction."""
from finance_multiagent.application.requests import RequestMetadata
from datetime import datetime, timedelta, timezone
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session
from finance_multiagent.application.runtime import tiers
from finance_multiagent.shared.serialization import iso
from finance_multiagent.shared.serialization import money
from finance_multiagent.shared.paging import page
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.application.accounts.access import workspace_scope
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.operations.model_budget import unknown_summary
from finance_multiagent.application.operations.audit import list_audit
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import encode_cursor


class NoticePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0, strict=True)
    enabled: dict[str, StrictBool] = Field(min_length=1, max_length=4)


def notice_preferences(session: Session = None):
    from finance_multiagent.application.operations.notifications import preferences
    return preferences(session,current_user(session).id)


def update_notice_preferences(body: NoticePreferences, session: Session = None):
    from finance_multiagent.application.operations.notifications import set_preferences
    result = set_preferences(session,current_user(session).id,body.expected_version,body.enabled)
    session.commit()
    return result


def resources(session: Session = None):
    from finance_multiagent.application.accounts.service import admin
    from finance_multiagent.infrastructure.persistence.program_queue import setting
    from finance_multiagent.harness.ports.sandbox import MAX_CALLS
    from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT
    from finance_multiagent.harness.ports.sandbox import MAX_QUEUE_SECONDS
    admin(session)
    return {"global_sandbox_slots":setting("GLOBAL_SLOTS",4,64), "workspace_sandbox_slots":setting("WORKSPACE_SLOTS",2,64),
            "sandbox_queue_seconds":setting("QUEUE_SECONDS", MAX_QUEUE_SECONDS, MAX_QUEUE_SECONDS),
            "ptc_max_calls":MAX_CALLS,"ptc_max_inflight":MAX_INFLIGHT}


def models(session: Session = None):
    current_user(session)
    return tiers()


def cost(session: Session = None, workspace_id: str | None = None, group_by: str = "tier",
         start: str | None = None, end: str | None = None,
         cursor: str | None = None, limit: int = 100):
    user = current_user(session)
    if group_by not in {"tier", "plan", "workspace"}:
        raise DomainError("invalid_argument", "group_by 仅支持 tier、plan 或 workspace")
    finish = _parse(end) if end else datetime.now(timezone.utc)
    begin = _parse(start) if start else finish - timedelta(days=30)
    if begin >= finish:
        raise DomainError("invalid_argument", "结束时间须晚于开始时间")
    if not 1 <= limit <= 200:
        raise DomainError("invalid_argument", "分页大小须为 1–200")
    filters = [workspace_scope(user), CostLedger.created_at >= begin, CostLedger.created_at < finish]
    if workspace_id:
        filters.append(CostLedger.workspace_id == owned_workspace(session, user, workspace_id).id)
    aggregates = (func.coalesce(func.sum(CostLedger.prompt_tokens), 0),
                  func.coalesce(func.sum(CostLedger.completion_tokens), 0),
                  func.coalesce(func.sum(CostLedger.cost_cny), 0), func.count())
    def summary(values):
        prompt, completion, amount, calls = values
        return dict(prompt_tokens=prompt, completion_tokens=completion, cost_cny=money(amount), model_calls=calls)
    base = select(*aggregates).select_from(CostLedger).join(Workspace, Workspace.id == CostLedger.workspace_id).where(*filters)
    total = summary(session.execute(base).one())
    if group_by == "tier":
        key = func.coalesce(func.nullif(CostLedger.model_tier, ""), "unknown")
    else:
        column, prefix = (CostLedger.plan_id, "pl_") if group_by == "plan" else (CostLedger.workspace_id, "ws_")
        key = func.coalesce(prefix + func.replace(cast(column, String), "-", ""), "none")
    query = base.add_columns(key).group_by(key).order_by(key)
    if cursor:
        query = query.having(key > decode_cursor(cursor, 1)[0])
    rows = session.execute(query.limit(limit + 1)).all()
    groups = [{"key": row[-1], **summary(row[:-1])} for row in rows[:limit]]
    unknown = unknown_summary(session, user)
    return {
        "group_by": group_by,
        "groups": groups,
        "next_cursor": encode_cursor([rows[limit-1][-1]]) if len(rows) > limit else None,
        "total": total,
        "unknown": {**unknown, "cost_cny": money(unknown["cost_cny"])},
        "from": iso(begin),
        "to": iso(finish),
    }


def _parse(value):
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise DomainError("invalid_argument", "时间区间格式无效") from error
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def audit_logs(actor: str | None = None, start: str | None = None,
               end: str | None = None, action: str | None = None,
               target_type: str | None = None, target_id: str | None = None, cursor: str | None = None,
               limit: int = 50, session: Session = None):
    rows, next_cursor = list_audit(
        session, action=action, target_type=target_type, target_id=target_id, cursor=cursor, limit=limit,
        actor=actor, begin=_parse(start) if start else None, end=_parse(end) if end else None,
    )
    items = [{
        "id": str(row.id), "actor_id": row.actor_id, "actor_role": row.actor_role, "action": row.action,
        "target_type": row.target_type, "target_id": None if row.target_id is None else str(row.target_id),
        "detail": row.detail, "ip": None if row.ip is None else str(row.ip), "created_at": iso(row.created_at),
    } for row in rows]
    return page(items, next_cursor)


class WorkspaceCaps(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    caps: dict[str, str]


def set_budget_caps(workspace_id: str, body: WorkspaceCaps, request: RequestMetadata, session: Session = None):
    from finance_multiagent.application.accounts.service import admin
    from finance_multiagent.harness.capabilities.budget.policy import validate_amounts
    from finance_multiagent.application.operations.audit import record
    admin(session)
    actor = current_user(session)
    ws = owned_workspace(session, actor, workspace_id, for_update=True)
    if ws.version != body.expected_version:
        raise DomainError("stale_version", "工作区版本已变更")
    caps = {k:str(v) for k,v in validate_amounts(body.caps).items()} if body.caps else {}
    ws.budget_caps = caps
    ws.version += 1
    record(session, actor=actor, workspace_id=ws.id, action="budget.caps_changed", target_type="workspace",
           target_id=ws.id, detail={"caps":caps}, request_id=request.request_id)
    session.commit()
    return {"caps":caps, "version":ws.version}

