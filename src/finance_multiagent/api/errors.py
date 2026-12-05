from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..core.domain import DomainError

STATUS = {
    'confirmation_required': 409,
    'state_conflict': 409, 'stale_execution': 409, 'unknown_call': 409,
    'permission_denied': 403, 'resource_not_found': 404, 'contract_violation': 422,
    'quota_exceeded': 429, 'budget_unconfigured': 503, 'dependency_unavailable': 503,
    'release_in_progress': 503,
    'cursor_invalid': 400, 'cursor_expired': 410, 'provenance_write_failed': 503,
    "context_overflow": 422,
    "source_authorization_required":403, "evidence_dependency":409, "context_pending_call":409,
    "memory_unavailable":503, "embedding_unavailable":503, "embedding_contract":502,
    "optional_task_degrade_denied":409,
    "approval_expired":409, "approval_not_pending":409, "artifact_not_exportable":409,
    "render_binding_mismatch":409, "provenance_incomplete":409,
    "invalid_argument": 400, "unauthenticated": 401, "forbidden": 403, "not_found": 404,
    "conflict": 409, "stale_version": 409, "idempotency_conflict": 409, "workspace_root_locked": 409,
    "thread_busy": 409, "turn_not_running": 409, "builtin_immutable": 409,
    "validation_failed": 422, "workspace_root_invalid": 422, "preview_unavailable": 422,
    "direct_task_invalid": 422, "invalid_mcp_transport": 422, "skill_selection_invalid": 422,
    "unknown_tool": 422, "payload_too_large": 413, "unsupported_media_type": 415,
    "unsupported_environment": 400, "budget_exceeded": 429, "rate_limited": 429,
    "upstream_unavailable": 503, "server_busy": 503, "connector_handshake_failed": 502,
    "upstream_timeout": 504,
    "not_implemented": 501, "internal_error": 500,
    "plan_state_invalid":409,"plan_not_paused":409,"plan_not_waiting":409,"task_not_failed":409,
    "task_not_revisable":422,"revision_limit_reached":409,"revision_in_progress":409,"attempt_limit_reached":409,
    "append_not_allowed":409,"append_limit_reached":409,"optional_task_unknown":422,"optional_task_already_active":409,
    "execution_mode_invalid":422,"execution_mode_forbidden":409,"delegated_graph_invalid":422,"dag_cycle":422,
    "skill_not_user_selectable":422,"skill_version_ambiguous":409,"skill_version_unavailable":404,
    "skill_template_mismatch":422,"skill_load_denied":403,"skill_cross_bundle_forbidden":422,
    "skill_reference_budget_exceeded":422,"skill_bundle_unavailable":503,"binding_invalid":422,
    "workflow_tool_unavailable":500,"tool_grant_invalid":422,"capability_unavailable":409,"mandatory_node_missing":422,
    "input_fingerprint_mismatch":409,"output_contract_violation":500,"sandbox_unavailable":503,
}


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def error_body(code, message, request, details=None):
    return {"error": {"code": code, "message": message, "details": details, "request_id": request_id(request)}}


def domain_response(request: Request, error: DomainError):
    status = STATUS.get(error.code, 400)
    headers = {}
    if error.retryable and status in {429, 503}:
        retry = (error.details or {}).get("retry_after") or 5
        headers["Retry-After"] = str(retry)
    return JSONResponse(error_body(error.code, error.message, request, error.details), status_code=status, headers=headers)


def validation_response(request: Request, exc: RequestValidationError):
    fields = [{"loc": list(err["loc"]), "type": err["type"]} for err in exc.errors()]
    return JSONResponse(error_body("validation_failed", "请求参数不符合约定", request, {"errors": fields}), 422)
