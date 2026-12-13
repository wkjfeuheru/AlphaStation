from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, select

from finance_multiagent.application.api.deps import db_session
from finance_multiagent.application.api.deps import request_id
from finance_multiagent.shared.paging import page
from finance_multiagent.application.api.stream import event_stream
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.conversations import service as conversation
from finance_multiagent.application.conversations.threads import _thread
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import TurnEvent
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.events import cursors as event_cursor
from finance_multiagent.shared.ids import encode_id

router = APIRouter(prefix="/api/v1")


@router.post("/threads", status_code=201)
def create_thread(payload: dict, request: Request, session: Session = Depends(db_session),
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    from finance_multiagent.application.conversations import threads as thread_service
    body, replay = thread_service.create_thread(session, payload, request_id(request), idempotency_key)
    headers = {"Location": f"/api/v1/threads/{body['id']}"}
    if replay:
        headers["Idempotent-Replay"] = "true"
    return JSONResponse(body, status_code=201, headers=headers)


@router.get("/threads/{thread_id}")
def get_thread(thread_id: str, session: Session = Depends(db_session)):
    from finance_multiagent.application.conversations import threads as thread_service
    return thread_service.get_thread(session, thread_id)


@router.patch("/threads/{thread_id}")
def patch_thread(thread_id: str, payload: dict, request: Request, session: Session = Depends(db_session),
                 if_match: str | None = Header(default=None, alias="If-Match")):
    from finance_multiagent.application.conversations import threads as thread_service
    return thread_service.patch_thread(session, thread_id, payload, if_match, request_id(request))


@router.get("/threads/{thread_id}/turns")
def turns(thread_id: str, status: str | None = None, cursor: str | None = None, limit: int | None = None,
          session: Session = Depends(db_session)):
    items, nxt = conversation.list_turns(session, thread_id, status, cursor, limit)
    return page(items, nxt)


@router.get("/threads/{thread_id}/messages")
def messages(thread_id: str, cursor: str | None = None, limit: int | None = None, session: Session = Depends(db_session)):
    items, nxt = conversation.list_messages(session, thread_id, cursor, limit)
    return page(items, nxt)


def thread_bounds(session, thread):
    low, high = session.execute(select(func.min(TurnEvent.thread_seq),func.max(TurnEvent.thread_seq))
        .where(TurnEvent.thread_id==thread.id)).one()
    return low, high or 0


@router.get("/threads/{thread_id}/research")
def research(thread_id: str, session: Session = Depends(db_session)):
    user = current_user(session)
    thread = _thread(session,user,thread_id,for_update=True)
    _, high = thread_bounds(session,thread)
    origin = select(PlanEvent.payload["origin_turn_id"].astext).where(
        PlanEvent.plan_id==Plan.id, PlanEvent.type=="plan.created").order_by(PlanEvent.seq).limit(1).scalar_subquery()
    rows = session.execute(select(Plan,origin).where(Plan.origin_thread_id==thread.id,
        Plan.workspace_id==thread.workspace_id).order_by(Plan.created_at.desc(),Plan.id.desc()).limit(100))
    from finance_multiagent.application.delivery.results.service import status_view
    return {"items":[{"id":encode_id("pl",plan.id), "title":plan.title, "origin_turn_id":turn_id,
        "execution_mode":plan.execution_mode, "execution_status":plan.execution_status or plan.status,
        "mode_rationale":plan.mode_rationale, "can_supplement":bool(plan.orchestration and
            (plan.root_spec or {}).get("initiator_id")==str(user.id) and
            plan.execution_status in {"PENDING","RUNNING","WAITING","RECOVERING"}),
        **status_view(session,plan)} for plan,turn_id in rows],
        "snapshot_seq":high,"event_cursor":event_cursor.encode("thread",thread.id,thread.workspace_id,user.id,high)}


@router.get("/threads/{thread_id}/snapshot")
def snapshot(thread_id: str, session: Session = Depends(db_session)):
    user = current_user(session)
    thread = _thread(session,user,thread_id,for_update=True)
    _, high = thread_bounds(session,thread)
    items, next_cursor = conversation.list_messages(session,thread_id,None,50)
    return {**page(items,next_cursor),"snapshot_seq":high,
            "event_cursor":event_cursor.encode("thread",thread.id,thread.workspace_id,user.id,high)}


@router.post("/threads/{thread_id}/messages", status_code=202)
def post_message(thread_id: str, payload: dict, request: Request, background: BackgroundTasks, session: Session = Depends(db_session),
                 idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    accepted = conversation.submit_message(session, thread_id, payload, idempotency_key, request_id(request), background=background)
    headers = {"Idempotent-Replay": "true"} if accepted.replay else {}
    return JSONResponse(accepted.body, status_code=202, headers=headers)


@router.post("/threads/{thread_id}/cancel")
def cancel(thread_id: str, payload: dict, request: Request, session: Session = Depends(db_session)):
    turn_id = payload.get("turn_id")
    if not turn_id:
        raise DomainError("invalid_argument", "turn_id 必填")
    return conversation.cancel_turn(session, thread_id, turn_id, request_id(request))


@router.get("/threads/{thread_id}/events")
def events(thread_id: str, request: Request, session: Session = Depends(db_session),
           last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
           turn_id: str | None = Query(default=None), cursor: str | None = Query(default=None)):
    user = current_user(session)
    thread = _thread(session, user, thread_id)
    ident, workspace, actor = thread.id, thread.workspace_id, user.id
    low, high = thread_bounds(session,thread)
    seq = event_cursor.position(last_event_id or cursor,"thread",ident,workspace,actor,earliest=low,latest=high)
    session.close()
    return event_stream(ident, seq, request, turn_id,
                        encode_seq=lambda n:event_cursor.encode("thread",ident,workspace,actor,n))


@router.post("/threads/{thread_id}/steer", status_code=202)
def steer(thread_id: str, payload: dict, request: Request, session: Session = Depends(db_session),
          idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    accepted = conversation.steer_turn(session, thread_id, payload, idempotency_key, request_id(request))
    return JSONResponse(accepted.body, status_code=202,
                        headers={"Idempotent-Replay": "true"} if accepted.replay else {})
