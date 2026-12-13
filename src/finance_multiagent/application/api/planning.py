from finance_multiagent.application.research import requests as use_cases
import asyncio
import json

from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from finance_multiagent.application.api.deps import DB, request_metadata
from finance_multiagent.application.accounts.access import owned_plan as owned
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import owned_workspace

router = APIRouter(prefix="/api/v1")


@router.get("/agent-roles")
def agent_roles(s: Session = DB):
    return use_cases.agent_roles(s=s)


@router.get("/plans/{plan_id}/instances")
def plan_instances(plan_id: str, s: Session = DB):
    return use_cases.plan_instances(plan_id=plan_id, s=s)


@router.get("/instances/{instance_id}")
def instance_detail(instance_id: str, s: Session = DB):
    return use_cases.instance_detail(instance_id=instance_id, s=s)








@router.post("/plans", status_code=201)
def create(
    request: Request, body: dict, key: str | None = Header(None, alias="Idempotency-Key"), s: Session = DB
):
    return use_cases.create(request=request_metadata(request), body=body, key=key, s=s)




@router.get("/plans")
@router.get("/workspaces/{workspace_id}/plans")
def listing(
    workspace_id: str | None = None,
    status: str | None = None,
    source: str | None = None,
    execution_mode: str | None = None,
    ticker: str | None = None,
    q: str | None = None,
    waiting_reason: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    return use_cases.listing(workspace_id=workspace_id, status=status, source=source, execution_mode=execution_mode, ticker=ticker, q=q, waiting_reason=waiting_reason, cursor=cursor, limit=limit, s=s)


@router.get("/plans/{plan_id}")
def detail(plan_id: str, s: Session = DB):
    return use_cases.detail(plan_id=plan_id, s=s)


@router.get('/plans/{plan_id}/tasks')
def plan_tasks(plan_id: str, s: Session = DB):
    return use_cases.plan_tasks(plan_id=plan_id, s=s)


@router.get('/plans/{plan_id}/supplements')
def list_supplements(plan_id: str, s: Session = DB):
    return use_cases.list_supplements(plan_id=plan_id, s=s)




@router.post('/plans/{plan_id}/supplements', status_code=202)
def supplement(plan_id: str, body: dict, request: Request, s: Session = DB,
               key: str | None = Header(None, alias='Idempotency-Key')):
    return use_cases.supplement(plan_id=plan_id, body=body, request=request_metadata(request), s=s, key=key)


@router.post('/plans/{plan_id}/route-confirmation', status_code=202)
def route_confirmation(plan_id: str, body: dict, request: Request, s: Session = DB,
                       key: str | None = Header(None, alias='Idempotency-Key'),
                       expected: str | None = Header(None, alias='If-Match')):
    return use_cases.route_confirmation(plan_id=plan_id, body=body, request=request_metadata(request), s=s, key=key, expected=expected)


@router.post('/tasks/{task_id}/cancel', status_code=202)
def cancel_task(task_id: str, body: dict, request: Request, s: Session = DB,
                key: str | None = Header(None, alias='Idempotency-Key'),
                expected: str | None = Header(None, alias='If-Match')):
    return use_cases.cancel_task(task_id=task_id, body=body, request=request_metadata(request), s=s, key=key, expected=expected)


@router.get("/tasks/{task_id}")
def task(task_id: str, s: Session = DB):
    return use_cases.task(task_id=task_id, s=s)


@router.get("/plans/{plan_id}/events")
def events(plan_id: str, request: Request, last: str | None = Header(None, alias="Last-Event-ID"),
           cursor: str | None = None, s: Session = DB):
    p = owned(s, plan_id)
    ident, workspace, user = p.id, p.workspace_id, current_user(s).id
    root_stream = p.runtime_version == 2
    from finance_multiagent.infrastructure.events import cursors as event_cursor
    try:
        token = last or cursor
        if root_stream:
            low, high = s.execute(select(func.min(PlanEvent.seq),func.max(PlanEvent.seq))
                                  .where(PlanEvent.plan_id==ident)).one()
            after = None if token=="0" else token
            start = event_cursor.position(after, "plan", ident, workspace, user, earliest=low, latest=high or 0)
        else:
            start = int(token or "0")
    except ValueError as exc:
        raise DomainError("invalid_argument", "无效事件游标") from exc
    s.rollback()

    def batch(cursor):
        with session_factory()() as db:
            owned_workspace(db, current_user(db), encode_id('ws', workspace))
            return list(
                db.scalars(
                    select(PlanEvent)
                    .where(PlanEvent.plan_id == ident, PlanEvent.seq > cursor)
                    .order_by(PlanEvent.seq)
                    .limit(200)
                )
            )

    async def stream():
        cursor = start
        import time

        heartbeat = time.monotonic()
        while not await request.is_disconnected():
            for row in await asyncio.to_thread(batch, cursor):
                cursor = row.seq
                public_cursor = event_cursor.encode('plan', ident, workspace, user, cursor) if root_stream else cursor
                yield (
                    f"id: {public_cursor}\nevent: {row.type}\ndata: "
                    + json.dumps({**row.payload, 'event_id': str(row.id), "seq": cursor}, ensure_ascii=False)
                    + "\n\n"
                )
            if time.monotonic() - heartbeat >= 15:
                yield ": heartbeat\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(0.4)

    from finance_multiagent.application.api.security import session_stream
    return StreamingResponse(
        session_stream(request, stream()),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


class ReconcilePTC(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invocation_ids: list[UUID] = Field(min_length=1, max_length=32)


@router.get("/plans/{plan_id}/ptc-reconciliation")
def ptc_reconciliation(plan_id: str, s: Session = DB):
    return use_cases.ptc_reconciliation(plan_id, s)


@router.post("/plans/{plan_id}/ptc-reconciliation")
def reconcile_ptc(plan_id: str, request: Request, body: ReconcilePTC, s: Session = DB,
                  key: str = Header(alias="Idempotency-Key"), expected: str = Header(alias="If-Match")):
    metadata = request_metadata(request)
    return use_cases.reconcile_ptc(plan_id, metadata, body.model_dump(mode="json"), key, expected, s)


@router.get("/plans/{plan_id}/timeline")
def timeline(plan_id: str, s: Session=DB):
    return use_cases.timeline(plan_id=plan_id, s=s)


@router.post("/plans/{plan_id}/pause", status_code=202)
def pause(plan_id: str, request: Request, s: Session = DB):
    return use_cases.pause(plan_id=plan_id, request=request_metadata(request), s=s)


@router.post("/plans/{plan_id}/initial-budget", status_code=202)
def complete_initial_budget(plan_id: str, request: Request, s: Session = DB,
                            expected: str | None = Header(None, alias="If-Match")):
    return use_cases.complete_initial_budget(plan_id=plan_id, request=request_metadata(request), s=s, expected=expected)


@router.post("/plans/{plan_id}/resume", status_code=202)
def resume(plan_id: str, request: Request, s: Session = DB):
    return use_cases.resume(plan_id=plan_id, request=request_metadata(request), s=s)


@router.post("/plans/{plan_id}/cancel")
def cancel(plan_id: str, request: Request, body: dict | None = None, s: Session = DB):
    return use_cases.cancel(plan_id=plan_id, request=request_metadata(request), body=body, s=s)


@router.post("/plans/{plan_id}/append-research", status_code=202)
def append(plan_id: str, request: Request, body: dict, s: Session = DB):
    return use_cases.append(plan_id=plan_id, request=request_metadata(request), body=body, s=s)




@router.post("/plans/{plan_id}/tasks/{task_id}/retry", status_code=202)
def retry(plan_id: str, task_id: str, request: Request, s: Session = DB):
    return use_cases.retry(plan_id=plan_id, task_id=task_id, request=request_metadata(request), s=s)


@router.post("/plans/{plan_id}/tasks/{task_id}/revise", status_code=202)
def revise(plan_id: str, task_id: str, request: Request, body: dict, s: Session = DB):
    return use_cases.revise(plan_id=plan_id, task_id=task_id, request=request_metadata(request), body=body, s=s)


@router.post("/plans/{plan_id}/tasks/{task_id}/degrade", status_code=202)
def degrade(plan_id: str, task_id: str, request: Request, body: dict | None=None, s: Session=DB):
    return use_cases.degrade(plan_id=plan_id, task_id=task_id, request=request_metadata(request), body=body, s=s)


@router.get("/plans/{plan_id}/provenance")
def plan_sources(
    plan_id: str,
    task_run_id: str | None = None,
    source: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    return use_cases.plan_sources(plan_id=plan_id, task_run_id=task_run_id, source=source, cursor=cursor, limit=limit, s=s)
