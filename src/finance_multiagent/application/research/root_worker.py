"""Execute the main agent under a persistent PlanRun, without a Task graph."""
from finance_multiagent.application.compat.profiles import profile_for_plan
import logging
from dataclasses import dataclass
from threading import Event, Thread
from uuid import UUID

from sqlalchemy import String, func, select
from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import execution as task_runtime
from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
from finance_multiagent.harness.runtime.ownership import INVOCATION

log = logging.getLogger(__name__)
_futures = set()
_branch_futures = set()


@dataclass
class RootAgentSpec:
    """AgentRuntime input specification; not a persisted or schedulable Task."""
    id: UUID
    brief: dict
    tool_grant: dict
    outputs_spec: dict
    skill_binding: dict | None
    workspace_id: UUID | None = None
    kind: str = 'agent'
    profile: str = 'leader'
    task_key: str = 'research'


def spec(plan):
    saved = plan.root_spec
    return RootAgentSpec(plan.id, saved['brief'], saved['tool_grant'], saved['outputs_spec'], saved.get('skill_binding'),
                         workspace_id=plan.workspace_id)


def durable_tools(tools, identity):
    def wrap(tool):
        def invoke(args):
            supplied_id = tool_call_id.get()
            if not supplied_id:
                raise DomainError('contract_violation', '工具调用缺少宿主绑定的逻辑身份')
            logical = f"v{identity['plan_version']}:{supplied_id}"
            with session_factory()() as s:
                p, run = root.guard(s, identity)
                if p.pause_requested:
                    raise DomainError('execution_paused', '研究已请求暂停')
                current = spec(p)
                if task_runtime.tool_hash(current, task_runtime.surface(s, current), p.source) != run.tool_surface_hash:
                    raise DomainError('permission_denied', '当前工具授权已变化，需重新核对执行权限')
                existing = s.scalar(select(root.ToolInvocation.id).where(root.ToolInvocation.plan_id == p.id,
                    root.ToolInvocation.logical_call_id == logical))
                call = root.begin_call(s, identity, logical, tool.name, args)
                if call.status in {'succeeded', 'failed'}:
                    from finance_multiagent.application.provenance.evidence import require_receipts
                    require_receipts(s,call.provenance_ids)
                    from finance_multiagent.application.provenance.evidence import run_content
                    value = call.result['return']
                    if run_content(s, run, value) != value:
                        raise DomainError("source_authorization_required", "已保存的工具结果受限")
                    return value
                if existing:
                    raise DomainError('unknown_call', '此调用尚未完成核实，禁止重复发送')
                call_id = call.id
                s.commit()
            token = ROOT_OWNER.set(identity)
            invocation_token = INVOCATION.set(call_id)
            try:
                value = tool.invoke(args)
                with session_factory()() as s:
                    from finance_multiagent.shared.ids import encode_id
                    references = [encode_id('prv', row) for row in s.scalars(select(ProvenanceRecord.id)
                        .where(ProvenanceRecord.invocation_id == call_id))]
                    from finance_multiagent.harness.runtime.ownership import FailedToolResult
                    error = None
                    if isinstance(value, FailedToolResult):
                        error, value = value.code, value.value
                    root.complete_call(s, identity, call_id, {'return': value}, provenance_ids=references, error=error)
                    s.commit()
                return value
            finally:
                INVOCATION.reset(invocation_token)
                ROOT_OWNER.reset(token)
        from dataclasses import replace
        trusted = replace(tool.trusted_spec, receipt_policy="backend") if tool.trusted_spec else None
        return ToolCall(tool.name, tool.description, tool.schema, invoke, emits_own_result=tool.emits_own_result,
                        receipt_policy="backend", qualified_name=tool.qualified_name, trusted_spec=trusted)
    return [wrap(tool) for tool in tools]


def _heartbeat(identity, done, stopped):
    while not done.wait(5):
        try:
            with session_factory()() as s:
                root.renew(s, identity)
                s.commit()
        except Exception:
            stopped.set()
            return


def dispatch(identity):
    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat, args=(identity, done, stopped), daemon=True)
    heartbeat.start()
    token = ROOT_OWNER.set(identity)
    try:
        from finance_multiagent.application.research.contracts.state import prepare
        if not prepare(identity):
            return
        with session_factory()() as s:
            p, run = root.guard(s, identity)
            if p.pause_requested:
                root.wait(s, identity, 'paused')
                s.commit()
                return
            if p.orchestration is not None:
                from finance_multiagent.application.research import orchestration as planning_runtime
                if p.orchestration.get('routing') == 'pending':
                    if not planning_runtime.initial_route(s, p, identity):
                        return
                    p, run = root.guard(s, identity)
                if profile_for_plan(p).planning != "off":
                    s.commit()
                    planning_runtime.planner_phase(identity)
                    return
            agent = spec(p)
            run.tool_surface_hash = task_runtime.tool_hash(agent, task_runtime.surface(s, agent), p.source)
            s.commit()

            def emit(kind, fields):
                with session_factory()() as events:
                    root.guard(events, identity, cancelling=True)
                    root.emit(events, p.id, kind, fields)
                    events.commit()

            def should_stop():
                if stopped.is_set():
                    return True
                with session_factory()() as control:
                    try:
                        current, _ = root.guard(control, identity)
                        return current.pause_requested
                    except DomainError:
                        return True

            result = task_runtime.execute(s, p, agent, run, should_stop, emit)
            s.rollback()
            p, run = root.guard(s, identity)
            if p.pause_requested:
                run.checkpoint_id = result[2]
                root.wait(s, identity, 'paused')
                s.commit()
                return
            outputs, usage, checkpoint, binding, written, *_ = result
            from finance_multiagent.application.delivery.artifacts import write_artifact
            for name, (kind, mime, raw) in written.items():
                write_artifact(s, p, agent, run, 'files/' + name, raw, kind, mime)
            for port, value in list(outputs.items()):
                if (p.orchestration or {}).get("delivery") and port in {"summary", "structured_result"}:
                    continue
                ref = write_artifact(s, p, agent, run, port, value)
                if agent.outputs_spec.get(port) == 'artifact':
                    outputs[port] = ref
            run.skill_binding = binding
            if p.orchestration is not None:
                from finance_multiagent.application.research.orchestration import observations
                from finance_multiagent.application.research.orchestration import park
                from finance_multiagent.application.research.orchestration import advance
                observed = observations(s, p)
                if observed['supplements']:
                    run.output_ports, run.checkpoint_id = outputs, checkpoint
                    park(s, identity, reason='new_requirements', checkpoint=checkpoint)
                    advance(s, p)
                    s.commit()
                    return
            proposal = (p.orchestration or {}).get('route_proposal')
            if proposal:
                from finance_multiagent.application.research.orchestration import reroute
                from finance_multiagent.application.research.routing import Features
                run.output_ports, run.usage_json, run.checkpoint_id = outputs, usage, checkpoint
                p.orchestration = {**p.orchestration, 'route_proposal': None}
                s.flush()
                choice = reroute(s, identity, Features.model_validate(proposal))
                if choice.selected_mode == 'direct':
                    finish_direct(s, identity, p, run, outputs, usage, checkpoint)
            else:
                finish_direct(s, identity, p, run, outputs, usage, checkpoint)
            s.commit()
    except Exception as exc:
        if not isinstance(exc, (DomainError, TurnCancelled)):
            log.exception('Root execution failed')
        with session_factory()() as s:
            p = root.locked(s, identity['plan_id'])
            try:
                if p.execution_status == 'CANCELLING':
                    root.settle_cancel(s, identity)
                elif p.pause_requested and not root.unresolved(s, p.id):
                    root.wait(s, identity, 'paused')
                elif getattr(exc, "code", None) == "agent_waiting":
                    from finance_multiagent.application.research.orchestration import park
                    wait_ref = (exc.details or {}).get("wait_ref") or ""
                    approval = wait_ref.removeprefix("tool-approval:") if wait_ref.startswith("tool-approval:") else None
                    park(s, identity, reason="tool_approval" if approval else "dependencies",
                         checkpoint=(exc.details or {}).get("checkpoint"))
                    p.orchestration = {**(p.orchestration or {}), "wait": {
                        **(p.orchestration or {}).get("wait", {}), "engine_pending": True, "approval_id": approval}}
                elif getattr(exc,"code",None) in {"context_overflow","context_pending_call","memory_required_unavailable",
                    "constraint_pending","constraint_clarification","constraint_unavailable","constraint_blocked",
                    "checkpoint_migration_required"}:
                    if exc.code == "constraint_clarification" and p.orchestration is not None:
                        contract = (p.orchestration or {}).get("research_contract") or {}
                        if contract:
                            p.orchestration = {**p.orchestration, "research_contract": {
                                **contract, "status": "clarify", "ambiguities": [exc.message]}}
                            root.emit(s, p.id, "constraints.waiting", {"reason": exc.code, "questions": [exc.message]})
                    root.wait(s, identity, exc.code)
                else:
                    root.fail(s, identity, exc)
                s.commit()
            except DomainError:
                s.rollback()  # An expired owner cannot mutate the replacement attempt.
    finally:
        ROOT_OWNER.reset(token)
        done.set()
        heartbeat.join()


def finish_direct(session, owner, plan, run, outputs, usage, checkpoint):
    config = (plan.orchestration or {}).get("delivery")
    if not config:
        root.finish(session, owner, outputs, usage=usage, checkpoint=checkpoint)
        return
    from finance_multiagent.application.delivery.results import quality as result_quality
    from finance_multiagent.application.delivery.results import review as result_runtime
    body = result_quality.ResultBody.model_validate(outputs.pop("structured_result", None) or
                                                     {"summary": outputs.get("summary") or "研究结果待核验"})
    if config["purpose"] != "internal_research" and body.kind == "answer":
        body = body.model_copy(update={"kind": "analysis"})
    result_runtime.start_review(session, owner, plan, run, body, usage=usage, checkpoint=checkpoint,
                                outputs=outputs)


def scheduler_candidates(after=None, *, recovery=False, limit=32):
    from sqlalchemy.orm import aliased
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.infrastructure.persistence.models.orchestration import Dependency
    from finance_multiagent.infrastructure.persistence.models.subagents import SubagentDispatch
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement
    from finance_multiagent.shared.clock import now

    wait_reason = Plan.orchestration["wait"]["reason"].astext
    has_input = select(Supplement.id).where(Supplement.plan_id == Plan.id, Supplement.status == "received",
        ~func.coalesce(Plan.orchestration["clarification_ids"].has_key(Supplement.id.cast(String)), False)).exists()
    root_due = select(PlanRun.id).where(PlanRun.id == Plan.current_plan_run_id,
        (PlanRun.lease_expires_at.is_(None)) | (PlanRun.lease_expires_at <= now())).exists()
    expired_branch = select(TaskRun.id).where(TaskRun.id == Task.current_task_run_id,
        (TaskRun.lease_expires_at.is_(None)) | (TaskRun.lease_expires_at <= now())).exists()
    parent = aliased(Task)
    blocked = select(Dependency.to_task_id).join(parent, parent.id == Dependency.from_task_id).where(
        Dependency.to_task_id == Task.id, Dependency.active, parent.status != "SUCCEEDED").exists()
    assigned = select(SubagentDispatch.id).where(SubagentDispatch.task_id == Task.id,
        SubagentDispatch.task_version == Task.task_version).exists()
    retryable = (Task.status == "WAITING") & Task.waiting_reason.in_(
        ["capability_unavailable", "sandbox_queued", "sandbox_export_pending", "sandbox_interrupted"])
    claimable = (~Plan.pause_requested & (Plan.orchestration["routing"].astext == "selected")
                 & ~blocked & ((Task.kind != "agent") | assigned)
                 & (Task.status.in_(["PENDING","READY","RECOVERING"]) | retryable))
    recoverable = (Task.status.in_(["RUNNING","CANCELLING"]) & expired_branch) | (
        (Task.status == "CANCELLING") & Task.current_task_run_id.is_(None))
    branch_work = select(Task.id).where(Task.plan_id == Plan.id, claimable | recoverable).exists()
    waiting_input = ((Plan.orchestration["routing"].astext == "clarify") | (wait_reason == "new_requirements")) & has_input
    waiting = (Plan.execution_status == "WAITING") & (waiting_input | branch_work |
        (Plan.pause_requested & Plan.active_since.is_not(None)))
    if recovery:
        waiting |= (Plan.execution_status == "WAITING") & wait_reason.in_(["dependencies","needs_attention"])
    query = select(Plan.id).where(Plan.runtime_version == 2, Plan.execution_status.in_(["PENDING","CANCELLING"]) |
        ((Plan.execution_status == "RUNNING") & (root_due | branch_work)) | waiting)
    if after:
        query = query.where(Plan.id > after)
    return query.order_by(Plan.id).limit(limit)


_scan_cursor = None
_recovery_cursor = None
_next_recovery = 0.0


def schedule(pool, branch_pool=None):
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import orchestration as planning_runtime
    from finance_multiagent.application.operations.release import permit_work

    _futures.difference_update(f for f in tuple(_futures) if f.done())
    _branch_futures.difference_update(f for f in tuple(_branch_futures) if f.done())
    # Bound local submissions: a lease is not acquired for work sitting in an unbounded executor queue.
    capacity = max(0, 4 - len(_futures))
    from time import monotonic
    global _scan_cursor, _next_recovery, _recovery_cursor
    with session_factory()() as s:
        candidates = list(s.scalars(scheduler_candidates(_scan_cursor)))
        _scan_cursor = candidates[-1] if len(candidates) == 32 else None
        if monotonic() >= _next_recovery:
            recovered = list(s.scalars(scheduler_candidates(_recovery_cursor, recovery=True)))
            candidates = list(dict.fromkeys([*candidates, *recovered]))
            _recovery_cursor = recovered[-1] if len(recovered) == 32 else None
            _next_recovery = monotonic() + (1 if _recovery_cursor else 30)
    for plan_id in candidates:
        try:
            with session_factory()() as s:
                if not permit_work(s, plan_id=plan_id):
                    continue
                plan = s.scalar(select(Plan).where(Plan.id == plan_id).with_for_update(skip_locked=True))
                if plan is None:
                    continue
                planning_runtime.advance(s, plan)
                if not (plan.orchestration is not None and plan.execution_status == 'CANCELLING'):
                    root.recover(s, plan_id)
                identity = root.claim(s, plan_id) if capacity else None
                branches = branch_runtime.claim(s, plan_id, capacity=max(0, 4-len(_branch_futures))) if branch_pool else []
                s.commit()
            if identity:
                _futures.add(pool.submit(dispatch, identity))
                capacity -= 1
            for owner in branches:
                _branch_futures.add(branch_pool.submit(branch_runtime.dispatch, owner))
        except Exception:
            log.exception('Root scheduler failed for %s', plan_id)


def serve(stopping):
    from concurrent.futures import ThreadPoolExecutor
    with (ThreadPoolExecutor(max_workers=4, thread_name_prefix='root') as pool,
          ThreadPoolExecutor(max_workers=4, thread_name_prefix='branch') as branches):
        while not stopping.wait(0.5):
            try:
                schedule(pool, branches)
            except Exception:
                log.exception('Root scheduler tick failed')
