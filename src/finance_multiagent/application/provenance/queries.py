"""Application commands and queries; caller supplies request metadata and transaction."""
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_multiagent.shared.serialization import iso
from finance_multiagent.shared.paging import page
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.application.accounts.access import workspace_scope
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.shared.paging import decode_cursor
from finance_multiagent.shared.paging import slice_page
from finance_multiagent.shared.paging import typed
from finance_multiagent.application.workspaces.service import _limit


def listing(session: Session = None, turn_id: str | None = None, plan_id: str | None = None,
            task_run_id: str | None = None, source: str | None = None, status: str | None = None,
            cursor: str | None = None, limit: int | None = None):
    user = current_user(session)
    limit = _limit(limit)
    stmt = select(ProvenanceRecord).join(Workspace, Workspace.id == ProvenanceRecord.workspace_id).where(workspace_scope(user))
    if turn_id:
        stmt = stmt.where(ProvenanceRecord.turn_id == parse_id("tu", turn_id, "turn 不存在"))
    if plan_id:
        stmt = stmt.where(ProvenanceRecord.plan_id == parse_id("pl", plan_id, "Plan 不存在"))
    if task_run_id:
        stmt = stmt.where(ProvenanceRecord.task_run_id == parse_id("tr", task_run_id, "TaskRun 不存在"))
    if source:
        stmt = stmt.where(ProvenanceRecord.source == source)
    if status:
        stmt = stmt.where(ProvenanceRecord.status == status)
    if cursor:
        created, ident = decode_cursor(cursor, 2)
        created, ident = typed(created, "dt"), typed(ident, "uuid")
        stmt = stmt.where((ProvenanceRecord.created_at < created) | (
            (ProvenanceRecord.created_at == created) & (ProvenanceRecord.id < ident)))
    rows = session.scalars(stmt.order_by(ProvenanceRecord.created_at.desc(), ProvenanceRecord.id.desc()).limit(limit + 1)).all()
    visible = [row for row in rows if _visible(session, user, row)]
    visible, nxt = slice_page(visible, limit, ("created_at", "id"))
    return page([provenance_body(row,session) for row in visible], nxt)


def detail(provenance_id: str, session: Session = None):
    user = current_user(session)
    row = session.get(ProvenanceRecord, parse_id("prv", provenance_id, "来源不存在"))
    if row is None or not _visible(session, user, row):
        raise DomainError("not_found", "来源不存在")
    return provenance_body(row,session)


def provenance_body(row,session=None):
    payload = {
        "id": encode_id("prv", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "turn_id": encode_id("tu", row.turn_id) if row.turn_id else None,
        "plan_id": encode_id("pl", row.plan_id) if row.plan_id else None,
        "task_run_id": encode_id("tr", row.task_run_id) if row.task_run_id else None,
        "agent": row.agent, "source": row.source, "tool": row.tool, "endpoint": row.endpoint,
        "params_redacted": row.params_redacted, "as_of": iso(row.as_of), "fetched_at": iso(row.fetched_at),
        "result_hash": row.result_hash, "result_artifact_ref": row.result_artifact_ref,
        "snippet": row.snippet, "uri": row.uri, "locator": row.locator,
        "status": row.status, "freshness": row.freshness, "pit_quality": row.pit_quality,
        "request_id": row.request_id, "cache_hit": row.cache_hit, "confidence": None,
        "warnings": row.warnings or [], "created_at": iso(row.created_at),
    }
    if session is not None:
        from finance_multiagent.application.provenance.evidence import access_state
        from finance_multiagent.application.provenance.evidence import refs_for
        availability = access_state(session,row.id)
        payload["availability"] = availability
        payload["evidence_ids"] = refs_for(session,row.id)
        if availability not in {"available","legacy"}:
            for key in ("params_redacted","snippet","uri","locator","result_artifact_ref","endpoint","warnings"):
                payload[key] = None
            payload["review_limit"] = "当前来源授权限制复核"
    if (payload.get("result_artifact_ref") or {}).get("path"):
        payload["result_artifact_ref"] = {k:v for k,v in payload["result_artifact_ref"].items() if k!="path"}
    return payload


def _visible(session, user, row):
    try:
        owned_workspace(session, user, encode_id("ws", row.workspace_id))
    except DomainError:
        return False
    return True

