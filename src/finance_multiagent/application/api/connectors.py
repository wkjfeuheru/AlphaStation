from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import db_session
from finance_multiagent.application.api.deps import request_id
from finance_multiagent.shared.paging import page
from finance_multiagent.application.sources import connectors

router = APIRouter(prefix="/api/v1")


@router.get("/connectors")
def listing(status: str | None = None, enabled: str | None = None, builtin: str | None = None, q: str | None = None,
            cursor: str | None = None, limit: int | None = None, session: Session = Depends(db_session)):
    connectors.ensure_builtins(session)
    items, nxt = connectors.list_connectors(session, status, enabled, builtin, q, cursor, limit)
    return page(items, nxt)


@router.post("/connectors", status_code=201)
def create(payload: dict, request: Request, session: Session = Depends(db_session)):
    body = connectors.create_connector(session, payload, request_id(request))
    return body


@router.get("/connectors/{name}")
def detail(name: str, session: Session = Depends(db_session)):
    return connectors.get_connector(session, name)


@router.patch("/connectors/{name}")
def patch(name: str, payload: dict, request: Request, session: Session = Depends(db_session)):
    return connectors.patch_connector(session, name, payload, request_id(request))


@router.delete("/connectors/{name}", status_code=204)
def remove(name: str, request: Request, session: Session = Depends(db_session)):
    connectors.delete_connector(session, name, request_id(request))
    return Response(status_code=204)


@router.post("/connectors/{name}/test")
def test(name: str, session: Session = Depends(db_session)):
    return connectors.test_connector(session, name)
