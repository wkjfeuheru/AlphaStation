"""Manual reconciliation restricted to proven pre-launch root capacity failures."""

from sqlalchemy import select

from finance_multiagent.application.research import controls, root_state
from finance_multiagent.harness.capabilities.ptc.runtime import program_identity
from finance_multiagent.infrastructure.persistence import tool_receipts
from finance_multiagent.infrastructure.persistence.models.execution import BudgetEntry, PlanRun, RecoveryContext
from finance_multiagent.infrastructure.persistence.models.memory_generation import SessionLogEntry
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from finance_multiagent.shared.errors import require


def evidence(session, plan, actor):
    controls.authorized(session, plan, actor)
    run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
    require(plan.execution_status == "WAITING" and plan.waiting_reason == "needs_attention"
            and run and run.plan_id == plan.id and run.status == "interrupted" and run.ended_at
            and run.workspace_id == plan.workspace_id and run.expected_plan_version == plan.plan_version,
            "state_conflict", "仅可核对当前版本已中断的主任务")
    recovery = session.scalar(select(RecoveryContext).where(
        RecoveryContext.plan_id == plan.id, RecoveryContext.plan_run_id == run.id,
        RecoveryContext.plan_version == plan.plan_version).order_by(RecoveryContext.created_at.desc()).limit(1))
    require(recovery, "state_conflict", "缺少中断恢复记录")
    calls = {c.logical_call_id: c for c in root_state.unresolved(session, plan.id)
             if c.status == "unknown" and c.tool == "execute_code" and c.plan_run_id == run.id
             and c.workspace_id == plan.workspace_id and c.task_run_id is None
             and str(c.id) in recovery.unresolved_call_ids and not c.provenance_ids
             and c.completed_at is None and c.result is None and c.error is None}
    if not calls:
        return {}
    # The result must be a host transcript, bound to this exact call, not model prose.
    stream = plan.origin_thread_id or plan.id
    events = session.scalars(select(PlanEvent).where(
        PlanEvent.plan_id == plan.id, PlanEvent.workspace_id == plan.workspace_id,
        PlanEvent.type == "harness.transcript.tool_result",
        PlanEvent.payload["run_id"].astext == str(run.id),
        PlanEvent.payload["tool"].astext == "execute_code"))
    found = {}
    for event in events:
        call_id = event.payload.get("call_id")
        if not isinstance(call_id, str) or len(parts := call_id.rsplit(":", 2)) != 3:
            continue
        call = calls.get(program_identity(parts[0], call_id))
        if not call:
            continue
        if call.id in found:
            found[call.id] = None
            continue
        found[call.id] = None
        if not call.created_at <= event.created_at <= run.ended_at:
            continue
        entry = session.scalar(select(SessionLogEntry).where(
            SessionLogEntry.stream_id == stream, SessionLogEntry.seq == event.thread_seq
        )) if plan.origin_thread_id else session.get(SessionLogEntry, event.id)
        if not entry or entry.stream_id != stream:
            continue
        body = entry.body
        payload = body.get("payload") or {}
        result = payload.get("result") or {}
        if (body.get("type") != event.type or body.get("workspace_id") != str(plan.workspace_id)
                or body.get("plan_id") != str(plan.id) or body.get("event_id") != str(entry.id)
                or payload.get("plan_seq") != event.seq or payload.get("call_id") != call_id
                or payload.get("run_id") != str(run.id) or payload.get("tool") != call.tool
                or not isinstance(result, dict) or result.get("status") != "error"
                or result.get("error") != "sandbox_capacity"):
            continue
        # An absent ticket alone proves nothing. Reject even cancelled or older tickets.
        if session.scalar(select(SandboxExecution.id).where(
                SandboxExecution.plan_id == plan.id, SandboxExecution.logical_id == call.logical_call_id).limit(1)):
            continue
        charge = tool_receipts.charge(call.logical_call_id, call.attempt)
        hold = session.get(BudgetEntry, (plan.id, "tool_calls", charge))
        if (hold and hold.status == "held" and hold.held == 1
                and tool_receipts.latest(session, plan.id, call.logical_call_id).id == call.id):
            found[call.id] = (call, {"invocation_id": str(call.id), "event_id": str(entry.id),
                                    "plan_seq": event.seq, "run_id": str(run.id),
                                    "previous_status": call.status, "error": "sandbox_capacity"})
    return {str(key): value for key, value in found.items() if value}


def settle(session, plan, actor, ids, version):
    # Caller owns the plan lock. Re-evaluate all evidence before touching any hold.
    controls.version(plan, version)
    items = evidence(session, plan, actor)
    require(ids and len(ids) == len(set(ids)) and set(ids) <= items.keys(),
            "unknown_call", "不能证明调用未启动，保留原回执")
    outcomes = []
    for ident in ids:
        call, proof = items[ident]
        root_state.emit(session, plan.id, "invocation.reconciled",
                        {**proof, "actor_id": str(actor.id), "status": "failed"})
        tool_receipts.finish(session, call, "failed", error="sandbox_capacity")
        outcomes.append({**proof, "status": "failed"})
    return {"items": outcomes, "execution_status": plan.execution_status}
