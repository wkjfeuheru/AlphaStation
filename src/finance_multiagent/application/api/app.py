import logging
import time

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from finance_multiagent.application.api.connectors import router as connectors_router
from finance_multiagent.application.api.errors import domain_response
from finance_multiagent.application.api.errors import error_body
from finance_multiagent.application.api.errors import validation_response
from finance_multiagent.application.api.files import router as files_router
from finance_multiagent.application.api.provenance import router as provenance_router
from finance_multiagent.application.api.knowledge import router as knowledge_router
from finance_multiagent.application.api.delivery import router as delivery_router
from finance_multiagent.application.api.settings import router as settings_router
from finance_multiagent.application.api.system import router as system_router
from finance_multiagent.application.api.threads import router as threads_router
from finance_multiagent.application.api.workspaces import router as workspaces_router
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.ids import encode_id

from finance_multiagent.application.api.security import authenticate
from finance_multiagent.application.api.automations import router as automations_router
from finance_multiagent.application.api.operations import router as operations_router
from finance_multiagent.application.api.accounts import router as accounts_router

from finance_multiagent.application.operations import health as readiness
from finance_multiagent.application.operations.health import dependency_checks

LOG = logging.getLogger(__name__)




app = FastAPI(title="Finance-MultiAgent", version="0.1.0", dependencies=[Depends(authenticate)])
app.include_router(accounts_router)
app.include_router(operations_router)
app.include_router(automations_router)
started = time.monotonic()
from finance_multiagent.application.api.planning import router as planning_router
from finance_multiagent.application.api.approvals import router as approval_router
app.include_router(approval_router)
from finance_multiagent.application.api.artifacts import router as artifacts_router
from finance_multiagent.application.api.skills import router as skills_router
app.include_router(planning_router)
app.include_router(artifacts_router)
app.include_router(skills_router)
app.include_router(workspaces_router)
app.include_router(files_router)
app.include_router(threads_router)
app.include_router(connectors_router)
app.include_router(provenance_router)
app.include_router(knowledge_router)
app.include_router(delivery_router)
app.include_router(settings_router)
app.include_router(system_router)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request.state.request_id = encode_id("req", new_uuid())
    from finance_multiagent.infrastructure.events.tracing import span
    with span("http.request", method=request.method, request_id=request.state.request_id) as current:
        response = await call_next(request)
        route=request.scope.get("route")
        current.set_attribute("route", route.path if route else "unknown")
        current.set_attribute("http.status_code",response.status_code)
    response.headers["X-Request-Id"] = request.state.request_id
    return response


@app.exception_handler(DomainError)
async def domain_errors(request: Request, exc: DomainError):
    return domain_response(request, exc)


@app.exception_handler(RequestValidationError)
async def validation_errors(request: Request, exc: RequestValidationError):
    return validation_response(request, exc)


@app.exception_handler(Exception)
async def unhandled_errors(request: Request, exc: Exception):
    LOG.exception("unhandled %s %s", request.method, request.url.path)
    return JSONResponse(error_body("internal_error", "服务暂时不可用", request), status_code=500)




















@app.get("/healthz")
def health():
    return {"status": "ok", "version": app.version, "uptime_s": int(time.monotonic() - started)}


@app.get("/readyz")
async def ready(checks: dict = Depends(dependency_checks)):
    core_ready = all(checks.get(name) == "ok" for name in ("postgres", "redis", "minio"))
    status = "ok" if core_ready and all(value == "ok" for value in checks.values()) else "degraded"
    return JSONResponse({"status": status, "checks": checks},
                        headers={"Last-Modified": readiness._ready_checked_at} if readiness._ready_checked_at else {},
                        status_code=200 if core_ready else 503)
