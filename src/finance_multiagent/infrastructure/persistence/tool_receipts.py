"""Single transactional invocation ledger for root, child and program calls.

Callers hold the plan/lease lock and own commit. Backend-specific result validation
stays with its resource adapter; reservation and immutable receipt rules live here.
"""
from sqlalchemy import select

from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from . import execution_budget as budget
from finance_multiagent.shared.serialization import digest


def charge(logical, attempt):
    return logical if attempt == 1 else f"{logical}:attempt:{attempt}"


def latest(session, plan_id, logical):
    return session.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == plan_id,
        ToolInvocation.logical_call_id == logical).order_by(ToolInvocation.attempt.desc()).limit(1))


def begin(session, plan, run, logical, name, arguments, *, retryable=lambda call: False):
    from finance_multiagent.harness.capabilities.permission.resources import require_approval_gate
    require_approval_gate(plan.root_spec["tool_grant"].get("ask", []), name)
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    fingerprint = digest(arguments)
    prior = latest(session, plan.id, logical)
    if prior:
        require(prior.params_hash == fingerprint and prior.tool == name,
                "idempotency_conflict", "同一调用身份不能改变工具或参数")
        if not retryable(prior):
            from finance_multiagent.harness.runtime.invocations import observe_receipt
            observe_receipt(prior.id,reused=True)
            return prior, False
    budget.check_time(session, plan)
    attempt = prior.attempt + 1 if prior else 1
    root_run = isinstance(run, PlanRun)
    budget.hold(session, plan.id, "tool_calls", charge(logical, attempt), 1,
                task_id=None if root_run else run.task_id)
    row = ToolInvocation(id=new_uuid(), workspace_id=plan.workspace_id, plan_id=plan.id,
        task_run_id=None if root_run else run.id, plan_run_id=run.id if root_run else None,
        logical_call_id=logical, attempt=attempt, tool=name, params_hash=fingerprint,
        status="running", provenance_ids=[], created_at=now())
    session.add(row)
    session.flush()
    emit(session, plan.id, "invocation.started", {"invocation_id": str(row.id),
        "logical_call_id": logical, "tool": name})
    return row, True


def finish(session, call, status, *, error=None, result=None, provenance_ids=None):
    value = call.result if result is None else result
    references = call.provenance_ids if provenance_ids is None else provenance_ids
    if call.status in {"succeeded", "failed"}:
        require((call.status, call.error, call.result, call.provenance_ids) ==
                (status, error, value, references), "idempotency_conflict", "调用结果不可覆盖")
        return
    call.status, call.error, call.result, call.provenance_ids = status, error, value, references
    call.completed_at = now()
    budget.settle(session, call.plan_id, "tool_calls", charge(call.logical_call_id, call.attempt), 1)
    emit(session, call.plan_id, "invocation." + status, {"invocation_id": str(call.id),
         **({"error": error} if error else {})})


_event_sink = None

def configure(event_sink):
    global _event_sink
    _event_sink = event_sink


def emit(session, plan_id, kind, payload):
    if _event_sink is None:
        raise RuntimeError("Invocation event sink has not been configured")
    return _event_sink(session, plan_id, kind, payload)
