"""Transactional root execution. External IO never runs under a state transaction."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from finance_multiagent.db.models import Plan, ProvenanceRecord, Workspace, User
from finance_multiagent.db.execution import PlanRun, ToolInvocation, RecoveryContext, EventReceipt
from finance_multiagent.db.orchestration import PlanEvent
from ..core.domain import DomainError
from ..core.ids import new_uuid, decode_id, encode_id
from ..core.clock import now
from finance_multiagent.services.execution_state import check_transition, TERMINAL
from finance_multiagent.services import execution_budget as budget
from finance_multiagent.services.task_graph import digest

LEASE_SECONDS = 30


def locked(session, plan_id):
    p = session.get(Plan, plan_id, with_for_update=True, populate_existing=True)
    if not p or p.runtime_version != 2:
        raise DomainError('state_conflict', '研究不属于根执行运行时')
    return p


def emit(session, plan_id, kind, fields):
    p = locked(session, plan_id)
    p.event_seq += 1
    p.updated_at = now()
    payload = {**fields, 'plan_id': encode_id('pl', p.id), 'plan_seq': p.event_seq,
               'ts': p.updated_at.isoformat()}
    event = PlanEvent(id=new_uuid(), workspace_id=p.workspace_id, plan_id=p.id, seq=p.event_seq,
                      type=kind, payload=payload, created_at=p.updated_at)
    if p.origin_thread_id:
        from finance_multiagent.events.store import lock_thread, append_event
        public_turn = fields.get('origin_turn_id') or session.scalar(select(PlanEvent.payload['origin_turn_id'].astext)
            .where(PlanEvent.plan_id == p.id, PlanEvent.type == 'plan.created'))
        lock_thread(session, p.origin_thread_id)
        mirror = append_event(session, workspace_id=p.workspace_id, thread_id=p.origin_thread_id,
                              turn_id=decode_id('tu', public_turn) if public_turn else None, event_type=kind, fields=payload)
        event.thread_id, event.thread_seq = p.origin_thread_id, mirror['seq']
    session.add(event)
    session.flush()
    from finance_multiagent.services.outbox import enqueue
    enqueue(session, 'root.event', {'event_id': str(event.id)}, identity=event.id)
    return event


def consume(session, consumer_id, event_id):
    return session.execute(insert(EventReceipt).values(consumer_id=consumer_id, event_id=event_id,
        processed_at=now()).on_conflict_do_nothing().returning(EventReceipt.event_id)).scalar_one_or_none() is not None


def transition(session, p, state, *, reason=None):
    check_transition(p.execution_status, state, root=True)
    productive_wait = False
    if p.orchestration is not None and state == 'WAITING':
        from .planning_runtime import is_active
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
        from finance_multiagent.db.delivery import PendingAction
        session.execute(update(PendingAction).where(PendingAction.plan_id == p.id,
            PendingAction.status == "pending").values(status="cancelled", version=PendingAction.version + 1))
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
    p = locked(session, identity['plan_id'])
    run = session.get(PlanRun, identity['run_id'], populate_existing=True)
    allowed = {'RUNNING', 'CANCELLING'} if cancelling else {'RUNNING'}
    if (not run or p.current_plan_run_id != run.id or p.execution_status not in allowed
            or run.status != 'running' or run.lease_token != identity['lease_token']
            or run.lease_epoch != identity['lease_epoch']
            or run.resolved_inputs.get('lease_plan_version', p.plan_version) != identity['plan_version']
            or run.expected_plan_version != p.plan_version
            or not run.lease_expires_at or run.lease_expires_at <= now()):
        raise DomainError('stale_execution', '执行权或输入版本已失效')
    if not cancelling and not authorized(session, p):
        raise DomainError('permission_denied', '研究执行权限已撤销或工作区已归档')
    return p, run


def renew(session, identity):
    p, run = guard(session, identity, cancelling=True)
    if p.execution_status == 'RUNNING':
        budget.check_time(session, p)
    run.heartbeat_at = now()
    run.lease_expires_at = run.heartbeat_at + timedelta(seconds=LEASE_SECONDS)


def unresolved(session, plan_id):
    return list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == plan_id,
        ToolInvocation.plan_run_id.is_not(None),
        ToolInvocation.status.in_(['running', 'unknown']))))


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
    if unresolved(session, p.id):
        raise DomainError('state_conflict', '在途调用未收尾，不能挂起执行')
    run.status, run.lease_expires_at = 'waiting', None
    transition(session, p, 'WAITING', reason=reason)


def resume(session, plan_id):
    from .release_control import require_resumption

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
        from .planning_runtime import advance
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
        from .planning_runtime import advance
        advance(session, p)
        return
    transition(session, p, 'CANCELLED')


def finish(session, identity, outputs, *, usage=None, checkpoint=None):
    p, run = guard(session, identity)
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
    budget.check_time(session, p)
    fingerprint = digest(params)
    prior = session.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == p.id,
        ToolInvocation.logical_call_id == logical_id).order_by(ToolInvocation.attempt.desc()))
    if prior:
        if prior.params_hash != fingerprint or prior.tool != tool:
            raise DomainError('idempotency_conflict', '同一调用身份不能改变工具或参数')
        return prior
    budget.hold(session, p.id, 'tool_calls', logical_id, 1)
    call = ToolInvocation(id=new_uuid(), workspace_id=p.workspace_id, plan_id=p.id, plan_run_id=run.id,
        logical_call_id=logical_id, attempt=1, tool=tool, params_hash=fingerprint, status='running',
        provenance_ids=[], created_at=now())
    session.add(call)
    session.flush()
    emit(session, p.id, 'invocation.started', {'invocation_id': str(call.id), 'logical_call_id': logical_id, 'tool': tool})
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
    status = 'failed' if error else 'succeeded'
    if call.status in {'succeeded', 'failed'}:
        if call.status != status or call.error != error or call.result != result or call.provenance_ids != provenance_ids:
            raise DomainError('idempotency_conflict', '调用结果不可覆盖')
        return
    call.status, call.result, call.provenance_ids, call.completed_at = status, result, provenance_ids, now()
    call.error = error
    budget.settle(session, p.id, 'tool_calls', call.logical_call_id, 1)
    emit(session, p.id, 'invocation.' + status, {'invocation_id': str(call.id), **({'error':error} if error else {})})
