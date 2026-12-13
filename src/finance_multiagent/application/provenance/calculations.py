"""One read contract for historical sandbox and workspace Bash calculations."""
from types import SimpleNamespace
from uuid import UUID

from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
from finance_multiagent.infrastructure.persistence.models.knowledge import CalculationRecord


def get_record(session, ident):
    historical = session.get(CalculationRecord, ident)
    if historical is not None:
        return historical
    call = session.get(WorkspaceToolCall, ident)
    if (call is None or call.tool != "bash" or call.status != "succeeded"
            or not call.result.get("calculation_ref") or not call.state.get("calculation")):
        return None
    return SimpleNamespace(execution_id=call.id, workspace_id=call.workspace_id,
                           plan_id=UUID(call.state["plan_id"]), task_run_id=UUID(call.state["run_id"]),
                           metadata_json=call.state["calculation"])
