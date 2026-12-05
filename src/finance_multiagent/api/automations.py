from fastapi import APIRouter, Header, Request, Response
from sqlalchemy import select

from finance_multiagent.api.deps import request_id
from finance_multiagent.api.planning import DB, paginate
from finance_multiagent.db.automation import Automation, AutomationJob
from ..automation import automation_runs, automations

router = APIRouter(prefix="/api/v1/automations")


@router.get("")
def list_automations(workspace_id: str | None = None, status: str | None = None, q: str | None = None,
                     cursor: str | None = None, limit: int = 50, s=DB):
    return paginate(s, automations.query(s, workspace_id, status, q), Automation.id, cursor, limit, automations.view, True)


@router.post("", status_code=201)
def create_automation(body: dict, request: Request, idempotency_key: str | None = Header(None), s=DB):
    return automations.create(s, body, idempotency_key=idempotency_key, request_id=request_id(request))


@router.get("/sources")
def sources(workspace_id: str, s=DB):
    from ..automation.automation_rules import list_sources

    return list_sources(s, workspace_id)


@router.get("/{item}")
def get_automation(item: str, s=DB):
    return automations.view(automations.permitted(s, item))


@router.patch("/{item}")
def update_automation(item: str, body: dict, request: Request, if_match: str | None = Header(None), s=DB):
    return automations.change(s, item, body, if_match, request_id(request))


@router.delete("/{item}", status_code=204)
def delete_automation(item: str, request: Request, if_match: str | None = Header(None), s=DB):
    automations.remove(s, item, if_match, request_id(request))
    return Response(status_code=204)


@router.post("/{item}/pause")
def pause(item: str, request: Request, if_match: str | None = Header(None), s=DB):
    return automations.change(s, item, {"status": "paused"}, if_match, request_id(request))


@router.post("/{item}/resume")
def resume(item: str, request: Request, if_match: str | None = Header(None), s=DB):
    return automations.change(s, item, {"status": "active"}, if_match, request_id(request))


@router.post("/{item}/run", status_code=202)
def run_now(item: str, idempotency_key: str | None = Header(None), s=DB):
    return automation_runs.manual(s, item, idempotency_key)


@router.get("/{item}/runs")
def list_runs(item: str, cursor: str | None = None, limit: int = 50, s=DB):
    row = automations.permitted(s, item, include_deleted=True)
    stmt = select(AutomationJob).where(AutomationJob.automation_id == row.id)
    return paginate(s, stmt, AutomationJob.id, cursor, limit, automations.run_view, True)


@router.get("/{item}/runs/{run_id}")
def run_detail(item: str, run_id: str, s=DB):
    return automations.get_run(s, item, run_id)

