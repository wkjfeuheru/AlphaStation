"""Host-assigned ownership; never populated from model/tool parameters."""
from contextvars import ContextVar
from dataclasses import dataclass

ROOT_OWNER = ContextVar('root_execution_owner', default=None)
TASK_OWNER = ContextVar('subagent_execution_owner', default=None)
INVOCATION = ContextVar('root_invocation_id', default=None)


@dataclass(frozen=True)
class FailedToolResult:
    code: str
    value: object


def tool_failure(code, value):
    """Preserve legacy model-facing payloads while reporting host-observed failures."""
    return FailedToolResult(code, value) if ROOT_OWNER.get() else value


def owner_columns(plan_id, task_run_id):
    owner = ROOT_OWNER.get()
    if owner and owner['plan_id'] == plan_id:
        return {'plan_run_id': owner['run_id'], 'task_run_id': None}
    return {'plan_run_id': None, 'task_run_id': task_run_id}
