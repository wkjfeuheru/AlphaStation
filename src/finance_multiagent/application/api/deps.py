from fastapi import Depends, Request

from finance_multiagent.application.requests import RequestMetadata
from finance_multiagent.infrastructure.persistence.session import sessions


def db_session():
    yield from sessions()


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def request_metadata(request: Request) -> RequestMetadata:
    return RequestMetadata(request_id(request), request.url.path)


DB = Depends(db_session)
