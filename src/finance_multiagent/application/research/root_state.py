"""Transactional root execution. External IO never runs under a state transaction."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.execution import RecoveryContext
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.tasks import check_transition
from finance_multiagent.harness.runtime.tasks import TERMINAL
from finance_multiagent.application.research import budget as budget
from finance_multiagent.shared.serialization import digest

LEASE_SECONDS = 30




def emit(session, plan_id, kind, fields):
    p = locked(session, plan_id)
    p.event_seq += 1
    p.updated_at = now()
    payload = {**{k: v for k, v in fields.items() if k != '_log'}, 'plan_id': encode_id('pl', p.id), 'plan_seq': p.event_seq,
               'ts': p.updated_at.isoformat()}
    event = PlanEvent(id=new_uuid(), workspace_id=p.workspace_id, plan_id=p.id, seq=p.event_seq,
                      type=kind, payload=payload, created_at=p.updated_at)
    if p.origin_thread_id:
        from finance_multiagent.infrastructure.events.streams import lock_thread
        from finance_multiagent.infrastructure.events.streams import append_event
        public_turn = fields.get('origin_turn_id') or session.scalar(select(PlanEvent.payload['origin_turn_id'].astext)
            .where(PlanEvent.plan_id == p.id, PlanEvent.type == 'plan.created'))
        lock_thread(session, p.origin_thread_id)
        mirror = append_event(session, workspace_id=p.workspace_id, thread_id=p.origin_thread_id,
                              turn_id=decode_id('tu', public_turn) if public_turn else None, event_type=kind,
                              fields={**payload, **({'_log': fields['_log']} if '_log' in fields else {})})
        event.thread_id, event.thread_seq = p.origin_thread_id, mirror['seq']
    else:
        from finance_multiagent.infrastructure.persistence.session_logs import capture
        capture(session, workspace=p.workspace_id, stream=p.id, event_id=event.id,
                kind=kind, fields={**payload, **({'_log': fields['_log']} if '_log' in fields else {})}, plan_id=p.id)
    session.add(event)
    session.flush()
    from finance_multiagent.infrastructure.events.outbox import enqueue
    enqueue(session, 'root.event', {'event_id': str(event.id)}, identity=event.id)
    return event




def transition(session, p, state, *, reason=None):
    check_transition(p.execution_status, state, root=True)
    productive_wait = False
    if p.orchestration is not None and state == 'WAITING':
        from finance_multiagent.application.research.orchestration import is_active
        productive_wait = is_active(session, p) and (reason == 'dependencies' or p.pause_requested)
    if state not in {'RUNNING', 'CANCELLING'} and not productive_wait and p.active_since is not None:
        budget.record_elapsed(session, p)
    p.execution_status = state
    if state == 'PENDING' and p.active_since is None and budget.ready(session, p.id):
        p.active_since = now()
    # Existing readers retain a projection until their resource contracts are replaced.
    p.status = {'PENDING': 'planned', 'RECOVERING': 'running', 'CANCELLING': 'running'}.get(state, state.lower())
    p.waiting_reason = ('paused' if reason == 'paused' else 'needs_attention') if state == 'WAITING' else None
    if state in TERMINAL:
        p.ended_at = now()
    session.flush()
    if state == "WAITING" and reason in {"quota_exceeded", "budget_exceeded"}:
        budget.pending_extension(session, p)
    if state in TERMINAL:
        from sqlalchemy import update
        from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
        session.execute(update(PendingAction).where(PendingAction.plan_id == p.id,
            PendingAction.status == "pending").values(status="cancelled", version=PendingAction.version + 1))
        from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
        session.execute(update(ToolApproval).where(ToolApproval.plan_id == p.id,
            ToolApproval.status == "pending").values(status="cancelled", version=ToolApproval.version + 1))
    emit(session, p.id, 'plan.' + state.lower(), {'execution_status': state, 'reason': reason})


def _identity(p, run):
    return {'plan_id': p.id, 'run_id': run.id, 'plan_version': p.plan_version,
            'lease_token': run.lease_token, 'lease_epoch': run.lease_epoch}


def authorized(session, plan):
    from uuid import UUID
    workspace = session.get(Workspace, plan.workspace_id, populate_existing=True)
    initiator = (plan.root_spec or {}).get('initiator_id')
    user = session.get(User, UUID(initiator) if initiator else workspace.owner_id, populate_existing=True)
    return bool(user and user.status == 'active' and workspace.status == 'active'
                and (user.id == workspace.owner_id or user.role == 'admin'))


def claim(session, plan_id):
    p = locked(session, plan_id)
    if p.execution_status != 'PENDING':
        return None
    if not authorized(session, p):
        transition(session, p, 'WAITING', reason='permission_denied')
        return None
    if not budget.ready(session, p.id):
        transition(session, p, 'WAITING', reason='budget_unconfigured')
        return None
    previous = session.get(PlanRun, p.current_plan_run_id) if p.current_plan_run_id else None
    attempt = (session.scalar(select(func.max(PlanRun.attempt)).where(PlanRun.plan_id == p.id)) or 0) + 1
    try:
        budget.check_time(session, p)
        if attempt > 1 and not (previous and previous.status == 'waiting'):
            budget.hold(session, p.id, 'recoveries', f'attempt:{attempt}', 1)
            budget.settle(session, p.id, 'recoveries', f'attempt:{attempt}', 1)
    except DomainError as error:
        if error.code not in {'quota_exceeded', 'budget_exceeded'}:
            raise
        transition(session, p, 'WAITING', reason=error.code)
        budget.pending_extension(session, p, error.details)
        return None
    p.lease_epoch += 1
    stamp = now()
    if previous and previous.status == 'waiting':
        run = previous
        run.status, run.lease_token, run.lease_epoch = 'running', uuid4(), p.lease_epoch
    else:
        run = PlanRun(id=new_uuid(), workspace_id=p.workspace_id, plan_id=p.id, attempt=attempt,
            expected_plan_version=p.plan_version, status='running', lease_token=uuid4(), lease_epoch=p.lease_epoch,
            supersedes_run_id=previous.id if previous else None,
            resolved_inputs={'inputs': p.inputs, 'ports': {}}, input_fingerprint=digest(p.inputs),
            effective_grant=(p.root_spec or {}).get('tool_grant', {}),
            skill_binding=(p.root_spec or {}).get('skill_binding'), created_at=stamp, started_at=stamp)
        session.add(run)
        session.flush()
        p.current_plan_run_id = run.id
    run.heartbeat_at, run.lease_expires_at = stamp, stamp + timedelta(seconds=LEASE_SECONDS)
    if p.orchestration is not None:
        run.resolved_inputs = {**run.resolved_inputs, 'lease_plan_version': p.plan_version}
    p.active_since = p.active_since or stamp
    p.started_at = p.started_at or stamp
    transition(session, p, 'RUNNING')
    return _identity(p, run)


def guard(session, identity, *, cancelling=False):
    from finance_multiagent.infrastructure.persistence.roots import guard as fenced
    return fenced(session, identity, authorized=authorized, cancelling=cancelling)


def renew(session, identity):
    p, run = guard(session, identity, cancelling=True)
    if p.execution_status == 'RUNNING':
        budget.check_time(session, p)
    run.heartbeat_at = now()
    run.lease_expires_at = run.heartbeat_at + timedelta(seconds=LEASE_SECONDS)




def recover(session, plan_id):
    p = locked(session, plan_id)
    run = session.get(PlanRun, p.current_plan_run_id) if p.current_plan_run_id else None
    if p.execution_status not in {'RUNNING', 'CANCELLING'} or not run:
        return
    if run.lease_expires_at and run.lease_expires_at > now():
        return
    calls = unresolved(session, p.id)
    for call in calls:
        call.status = 'unknown'
    if p.execution_status == 'CANCELLING':
        if not calls:
            run.status, run.ended_at = 'cancelled', now()
            transition(session, p, 'CANCELLED')
        else:
            budget.record_elapsed(session, p)
        return
    run.status, run.ended_at = 'interrupted', now()
    session.add(RecoveryContext(id=new_uuid(), plan_id=p.id, plan_run_id=run.id,
        plan_version=run.expected_plan_version,
        checkpoint_ref={'thread_id': run.resolved_inputs.get('checkpoint_thread', f'plan:{p.id}:v{run.expected_plan_version}'),
                        'checkpoint_id': run.checkpoint_id},
        unresolved_call_ids=[str(c.id) for c in calls], created_at=now()))
    transition(session, p, 'RECOVERING')
    transition(session, p, 'WAITING' if calls else 'PENDING', reason='unknown_call' if calls else None)


def wait(session, identity, reason):
    p, run = guard(session, identity)
    from finance_multiagent.application.research.contracts.state import WAIT_REASONS
    if p.orchestration is not None and reason in WAIT_REASONS:
        p.orchestration = {**p.orchestration, "wait": {"reason": reason}}
    if unresolved(session, p.id):
        raise DomainError('state_conflict', '在途调用未收尾，不能挂起执行')
    run.status, run.lease_expires_at = 'waiting', None
    transition(session, p, 'WAITING', reason=reason)


def resume(session, plan_id):
    from finance_multiagent.application.operations.release import require_resumption

    require_resumption(session, plan_id)
    p = locked(session, plan_id)
    if unresolved(session, p.id):
        raise DomainError('unknown_call', '外部调用结果尚待核实')
    transition(session, p, 'PENDING')


def cancel(session, plan_id, reason):
    p = locked(session, plan_id)
    if p.execution_status in TERMINAL or p.execution_status == 'CANCELLING':
        return
    running = p.execution_status == 'RUNNING'
    transition(session, p, 'CANCELLING', reason=reason)
    if p.orchestration is not None:
        from finance_multiagent.application.research.orchestration import advance
        advance(session, p)
        return
    if not running and not unresolved(session, p.id):
        run = session.get(PlanRun, p.current_plan_run_id) if p.current_plan_run_id else None
        if run and run.status not in {'interrupted', 'succeeded', 'failed', 'cancelled'}:
            run.status, run.ended_at = 'cancelled', now()
        transition(session, p, 'CANCELLED')


def settle_cancel(session, identity):
    p, run = guard(session, identity, cancelling=True)
    if p.execution_status != 'CANCELLING' or unresolved(session, p.id):
        return
    run.status, run.ended_at, run.lease_expires_at = 'cancelled', now(), None
    if p.orchestration is not None:
        from finance_multiagent.application.research.orchestration import advance
        advance(session, p)
        return
    transition(session, p, 'CANCELLED')


def finish(session, identity, outputs, *, usage=None, checkpoint=None):
    p, run = guard(session, identity)
    from finance_multiagent.application.research.contracts.state import require_completion
    require_completion(session, p, outputs)
    from finance_multiagent.application.workspaces.tool_execution import pending_for_plan
    if pending_for_plan(session, p.id):
        raise DomainError("workspace_recovery_required", "Workspace tools require recovery")
    if unresolved(session, p.id):
        raise DomainError('unknown_call', '调用结果未核实，不能完成执行')
    run.output_ports, run.usage_json, run.checkpoint_id = outputs, usage or {}, checkpoint
    run.status, run.ended_at, run.lease_expires_at = 'succeeded', now(), None
    transition(session, p, 'SUCCEEDED')


def fail(session, identity, error):
    p, run = guard(session, identity)
    run.error = str(error)
    if unresolved(session, p.id) or getattr(error, 'code', None) in {'quota_exceeded', 'budget_exceeded', 'provenance_write_failed'}:
        run.lease_expires_at = now()
        recover(session, p.id)
        if p.execution_status == 'PENDING':
            transition(session, p, 'WAITING', reason=getattr(error, 'code', 'needs_attention'))
            if getattr(error,'code',None) in {'quota_exceeded','budget_exceeded'}:
                budget.pending_extension(session,p,error.details)
    else:
        run.status, run.ended_at, run.lease_expires_at = 'failed', now(), None
        transition(session, p, 'FAILED', reason=str(error))


def begin_call(session, identity, logical_id, tool, params):
    p, run = guard(session, identity)
    from finance_multiagent.infrastructure.persistence.tool_receipts import begin
    call, _ = begin(session, p, run, logical_id, tool, params)
    return call



def complete_call(session, identity, call_id, result, *, provenance_ids, error=None):
    p, run = guard(session, identity, cancelling=True)
    call = session.get(ToolInvocation, call_id)
    if not call or call.plan_id != p.id or call.plan_run_id != run.id:
        raise DomainError('state_conflict', '调用归属不匹配')
    for public in provenance_ids:
        try:
            record = session.get(ProvenanceRecord, decode_id('prv', public))
        except (ValueError, DomainError):
            record = None
        if (not record or record.workspace_id != p.workspace_id or record.plan_id != p.id
                or record.invocation_id != call.id or record.plan_run_id != run.id):
            raise DomainError('provenance_write_failed', '调用证据尚未持久化')
    from finance_multiagent.infrastructure.persistence.tool_receipts import finish
    finish(session, call, 'failed' if error else 'succeeded', error=error,
           result=result, provenance_ids=provenance_ids)

from finance_multiagent.infrastructure.persistence.roots import locked, consume, unresolved
