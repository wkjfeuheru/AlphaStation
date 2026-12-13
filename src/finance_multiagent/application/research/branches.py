"""Lease, execute and settle versioned tool branches of a research plan."""
from finance_multiagent.application.compat.profiles import profile_for_plan
from datetime import timedelta
import logging
from threading import Event, Thread
from uuid import UUID, uuid4

from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import planning as graph
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import budget as budget
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.ownership import INVOCATION
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest

log = logging.getLogger(__name__)


def tool_for(session, plan, node):
    graph.require_host_tool_mode(plan)
    from finance_multiagent.harness.capabilities.permission.resources import require_approval_gate
    require_approval_gate(plan.root_spec["tool_grant"].get("ask", []), node.tool)
    from finance_multiagent.application.research.root_worker import spec
    from finance_multiagent.application.research.execution import surface
    agent = spec(plan)
    if (agent.tool_grant or {}).get("capabilities"):
        for view, schema in surface(session, agent):
            if view.qualified_name == node.tool:
                return view, schema
    raise DomainError("capability_unavailable", "所需只读工具未授权或不可用", {"tool": node.tool})


def validate_task(session, plan, node):
    if node.kind == "ptc":
        from finance_multiagent.application.research.programs import validate_stage
        return validate_stage(session, plan, node)
    if node.kind == 'agent':
        from finance_multiagent.application.research.roles import active
        return active(node.role_id).fingerprint
    return digest(tool_for(session, plan, node)[1])


def unresolved(session, task):
    if not task.current_task_run_id:
        return []
    return list(session.scalars(select(ToolInvocation).where(
        ToolInvocation.task_run_id == task.current_task_run_id,
        ToolInvocation.status.in_(["running", "unknown"]))))


def inputs_for(session, task):
    args = dict(task.brief["arguments"])
    for arg, ref in task.input_bindings.items():
        producer = session.get(Task, UUID(ref["producer_task_id"]))
        require(producer and producer.plan_id == task.plan_id and producer.status == "SUCCEEDED"
                and producer.task_version == ref["producer_version"], "binding_invalid", "前驱输出已失效")
        run = session.get(TaskRun, producer.current_task_run_id)
        require(run and run.status == "succeeded" and run.task_version == producer.task_version
                and ref["output_port"] in (run.output_ports or {}), "binding_invalid", "缺少有效输出端口")
        from finance_multiagent.application.provenance.evidence import run_content
        args[arg] = run_content(session,run,run.output_ports[ref["output_port"]])
        require(not isinstance(args[arg],dict) or args[arg].get("availability") not in {"expired","restricted"},
                "source_authorization_required","依赖的前驱证据已失去使用授权")
    return args


def claim(session, plan_id, *, capacity, validate=validate_task):
    plan = root.locked(session, plan_id)
    if (plan.orchestration is None or profile_for_plan(plan).planning == "off"
            or plan.execution_status not in {"RUNNING", "WAITING", "PENDING", "RECOVERING"}
            or not plan.current_plan_run_id or plan.pause_requested
            or plan.orchestration.get("routing") != "selected" or not root.authorized(session, plan)):
        return []
    from finance_multiagent.application.research.contracts.state import view as contract_view
    contract = contract_view(plan)
    if contract is None or contract["status"] != "ready":
        return []
    tasks = graph.rows(session, plan)
    definitions = graph.definitions(session, plan, tasks)
    owners = []
    running = sum(t.status in {"RUNNING", "CANCELLING"} for t in tasks.values())
    limit = min(capacity, max(0, 4 - running))
    for key, task in sorted(tasks.items()):
        recheck = task.status == 'WAITING' and task.waiting_reason in {
            'capability_unavailable','sandbox_queued','sandbox_export_pending','sandbox_interrupted'
        }
        if not recheck and task.status not in {"PENDING", "READY", "RECOVERING"}:
            continue
        if any(tasks[p].status != "SUCCEEDED" for p in definitions[key].depends_on):
            continue
        delegated = None
        prepared = None
        sandbox = None
        refs = []
        if task.kind == "agent":
            from finance_multiagent.application.research import delegation as subagents
            from finance_multiagent.application.research import agent_tools as subagent_tools
            delegated = subagents.registration(session, task)
            if delegated is None or not profile_for_plan(plan).delegate:
                continue
        try:
            tool_hash = validate(session, plan, definitions[key])
            args = inputs_for(session, task)
            from finance_multiagent.application.provenance.source_conflicts import resolve_inputs
            program = definitions[key].program
            direct_refs = delegated.input_refs if delegated else program.input_refs if program else ()
            args = resolve_inputs(session, plan, task, args, direct_refs)
            if task.kind == "ptc" and definitions[key].program is not None and len(owners) < limit:
                from finance_multiagent.application.research.programs import prepare_stage
                sandbox, frozen = prepare_stage(session, plan, task, definitions[key], args)
                if sandbox.status == "queued":
                    graph.transition(session, task, "WAITING", "sandbox_queued")
                    continue
                if sandbox.retry_after and sandbox.retry_after > now():
                    continue
                if sandbox.status == "failed":
                    graph.transition(session, task, "FAILED", sandbox.error)
                    continue
            if delegated:
                prepared = subagent_tools.effective(session, plan, delegated)
                refs = list(delegated.input_refs)
                # References transferred through output ports retain their producer boundary.
                for value in (args[name] for name in task.input_bindings):
                    if not isinstance(value, dict):
                        continue
                    for ref in result_refs(value, "provenance_ids", "provenance_id"):
                        subagents.material(session, plan, ref)
                        refs.append(ref)
                    for ref in result_refs(value,"evidence_ids","evidence_id"):
                        subagents.material(session,plan,ref)
                        refs.append(ref)
                    candidates = result_refs(value, "artifact_refs", "result_artifact_ref")
                    for item in candidates:
                        if isinstance(item, dict) and item.get("artifact_id"):
                            subagents.material(session, plan, item["artifact_id"])
                            refs.append(item["artifact_id"])
        except DomainError as error:
            if error.code in {"sandbox_capacity","sandbox_timeout","sandbox_program_failed"}:
                graph.transition(session, task, "FAILED", error.code)
            elif not recheck or task.waiting_reason != error.code:
                if error.code == "sandbox_unavailable":
                    graph.transition(session, task, "WAITING", "sandbox_interrupted")
                    continue
                graph.transition(session, task, "WAITING", error.code)
            continue
        previous = session.get(TaskRun, task.current_task_run_id) if task.current_task_run_id else None
        from finance_multiagent.application.research.contracts.state import stamp as contract_stamp
        resolved = {"arguments": args, "research_contract": contract_stamp(plan)}
        if sandbox:
            resolved["sandbox_inputs"] = frozen
        prior_instance = None
        if delegated:
            resolved["material_refs"] = list(dict.fromkeys(refs))
            if previous and previous.task_version == task.task_version:
                from finance_multiagent.infrastructure.persistence.models.subagents import SubagentInstance
                prior_instance = session.scalar(select(SubagentInstance).where(SubagentInstance.task_run_id == previous.id))
                if prior_instance:
                    if ({k:v for k,v in previous.resolved_inputs.items() if k != "research_contract"}
                            != {k:v for k,v in resolved.items() if k != "research_contract"}):
                        if task.status != "WAITING":
                            graph.transition(session, task, "WAITING", "input_fingerprint_mismatch")
                        continue
                    if any(prepared[key].get(name) != version
                           for key, values in prior_instance.effective_grant.items()
                           for name, version in values.items()):
                        if not recheck:
                            graph.transition(session, task, "WAITING", "capability_unavailable")
                        continue
                    prepared = prior_instance.effective_grant
        if task.status != "READY":
            graph.transition(session, task, "READY")
        if len(owners) >= limit:
            continue
        stamp, ident = now(), new_uuid()
        try:
            budget.check_time(session, plan)
            if previous:
                budget.hold(session, plan.id, "recoveries", f"task-retry:{task.id}:{task.attempts + 1}", 1)
                budget.settle(session, plan.id, "recoveries", f"task-retry:{task.id}:{task.attempts + 1}", 1)
        except DomainError as error:
            if sandbox and sandbox.status == "reserved":
                from finance_multiagent.infrastructure.persistence.program_queue import change
                change(session, sandbox, "failed", error.code)
            graph.transition(session, task, "WAITING", error.code)
            continue
        task.attempts += 1
        run = TaskRun(id=ident, workspace_id=task.workspace_id, plan_id=plan.id, plan_run_id=plan.current_plan_run_id,
                      task_id=task.id, task_version=task.task_version, attempt=task.attempts, status="running",
                      supersedes_run_id=previous.id if previous else None, lease_token=uuid4(), lease_epoch=task.attempts,
                      lease_expires_at=stamp + timedelta(seconds=root.LEASE_SECONDS), resolved_inputs=resolved,
                      input_fingerprint=digest(resolved) if delegated else digest(args),
                      tool_surface_hash=tool_hash, started_at=stamp, created_at=stamp)
        session.add(run)
        if sandbox and sandbox.status == "reserved":
            session.flush()
            sandbox.task_run_id = ident
        if delegated:
            session.flush()
            instance = subagents.add_attempt(session, delegated, run, prepared)
            if prior_instance:
                instance.loaded = {key: {name: value for name, value in prior_instance.loaded[key].items()
                                         if prepared[key].get(name) == value} for key in prepared}
        task.current_task_run_id, task.started_at = ident, task.started_at or stamp
        graph.transition(session, task, "RUNNING")
        identity = {"plan_id": plan.id, "task_id": task.id, "task_key": key, "run_id": ident,
                    "lease_token": run.lease_token, "lease_epoch": run.lease_epoch, "task_version": run.task_version}
        if sandbox:
            identity["sandbox_id"] = sandbox.id
        owners.append(identity)
    return owners


def result_refs(value, plural, singular):
    items = value.get(plural)
    single = value.get(singular)
    return (items if isinstance(items, list) else []) + ([single] if single else [])


def guard(session, owner, *, settle=False):
    from finance_multiagent.infrastructure.persistence.branches import guard as fenced
    return fenced(session, owner, authorized=root.authorized, settle=settle)


def finish(session, owner, outputs, *, error=None):
    plan, task, run = guard(session, owner, settle=True)
    from finance_multiagent.application.workspaces.tool_execution import pending_for_plan
    require(not pending_for_plan(session, plan.id, run.id), "workspace_recovery_required", "Workspace tools require recovery")
    require(not unresolved(session, task), "unknown_call", "分支调用仍待核实")
    run.ended_at, run.lease_expires_at = now(), None
    if task.status == "CANCELLING" or plan.execution_status == "CANCELLING":
        run.late_output_ports, run.status = outputs, "cancelled"
        if task.status != "CANCELLING":
            graph.transition(session, task, "CANCELLING", "研究取消")
        graph.transition(session, task, "CANCELLED")
    elif error:
        run.error, run.status = error, "failed"
        task.last_error = error
        graph.transition(session, task, "FAILED", error)
    else:
        run.output_ports, run.status = outputs, "succeeded"
        graph.transition(session, task, "SUCCEEDED")


def recover(session, plan):
    for task in graph.rows(session, plan).values():
        if task.status not in {"RUNNING", "CANCELLING"}:
            continue
        run = session.get(TaskRun, task.current_task_run_id) if task.current_task_run_id else None
        if not run:
            if task.status == "CANCELLING":
                graph.transition(session, task, "CANCELLED")
            continue
        if run.lease_expires_at and run.lease_expires_at > now():
            continue
        calls = unresolved(session, task)
        if task.kind in {"ptc","agent"}:
            from finance_multiagent.application.research.programs import reconcile_expired
            calls, stopped = reconcile_expired(session, task, run, calls)
            if not stopped:
                continue
        for call in calls:
            call.status = "unknown"
        if task.status == "CANCELLING" and calls:
            continue
        run.ended_at = now()
        if task.status == "CANCELLING":
            run.status = "cancelled"
            graph.transition(session, task, "CANCELLED")
        else:
            run.status = "interrupted"
            graph.transition(session, task, "RECOVERING")
            if calls:
                graph.transition(session, task, "WAITING", "unknown_call")


def dispatch(owner, *, registry=None, ptc=None):
    from finance_multiagent.application.research.execution import REGISTRY
    registry = registry or REGISTRY
    call_id = None
    done = Event()

    def renew():
        while not done.wait(5):
            try:
                with session_factory()() as s:
                    _, _, run = guard(s, owner, settle=True)
                    run.lease_expires_at = now() + timedelta(seconds=root.LEASE_SECONDS)
                    s.commit()
            except Exception:
                return

    heartbeat = Thread(target=renew, daemon=True)
    heartbeat.start()
    try:
        with session_factory()() as s:
            plan, task, run = guard(s, owner)
            agent_task = task.kind == "agent"
        if owner.get("sandbox_id"):
            from finance_multiagent.application.research.programs import execute_stage
            result = execute_stage(owner, registry)
            with session_factory()() as s:
                finish(s, owner, {"result":result})
                s.commit()
            return
        if agent_task:
            from finance_multiagent.application.research import subagent_worker as subagent_runtime
            subagent_runtime.execute(owner, registry=registry)
            return
        with session_factory()() as s:
            plan, task, run = guard(s, owner)
            node = graph.Node(key=owner["task_key"], kind=task.kind, objective=task.brief["objective"],
                              tool=task.brief["tool"], role_id=task.brief.get('role_id'))
            args = run.resolved_inputs["arguments"]
            if task.kind == "tool":
                view, schema = tool_for(s, plan, node)
                require(digest(schema) == run.tool_surface_hash, "capability_unavailable", "工具契约已变化")
                from jsonschema import ValidationError, validate
                from referencing import Registry
                try:
                    validate(args, schema["input_schema"], registry=Registry())
                except ValidationError as exc:
                    raise DomainError("contract_violation", "工具输入不符合当前契约") from exc
            elif task.kind == 'ptc':
                require(ptc is not None and not plan.orchestration["constraints"].get("no_code"),
                        "capability_unavailable", "PTC 执行器未授权或不可用")
            logical = f"task:{task.id}:v{task.task_version}"
            prior = s.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == plan.id,
                                                          ToolInvocation.logical_call_id == logical))
            if prior:
                require(prior.status == "succeeded" and prior.params_hash == digest(args),
                        "unknown_call", "分支调用已发送，禁止重复执行")
                from finance_multiagent.application.provenance.evidence import require_receipts
                require_receipts(s,prior.provenance_ids)
                finish(s, owner, prior.result)
                s.commit()
                return
            budget.check_time(s, plan)
            budget.hold(s, plan.id, "tool_calls", logical, 1)
            call_id = new_uuid()
            s.add(ToolInvocation(id=call_id, workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
                 logical_call_id=logical, attempt=1, tool=node.tool or "ptc.stage", params_hash=digest(args),
                 status="running", provenance_ids=[], created_at=now()))
            root.emit(s, plan.id, "invocation.started", {"invocation_id": str(call_id), "task_id": str(task.id)})
            s.commit()

        token = INVOCATION.set(call_id)
        try:
            if node.kind == "tool":
                with session_factory()() as io:
                    value = registry.call(io, connector_name=view.server_id, original_name=view.original_name, expected_view=view,
                        params=args, workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
                        turn_id=None, thread_id=plan.origin_thread_id, agent="leader", tool_call_id=str(call_id),
                        fresh=bool(plan.orchestration["constraints"].get("fresh")))
                require(value.get("provenance_id"), "provenance_write_failed", "分支未返回证据引用")
                value = {k:value[k] for k in ("provenance_id","evidence_ids","financial_facts","cache_hit","status","result_artifact_ref",
                                             "preview_head","preview_tail") if k in value}
            else:
                value = ptc(args)
                require(isinstance(value, dict) and isinstance(value.get('summary'), str) and
                        len(value['summary']) <= 16000 and isinstance(value.get('artifact_refs'), list) and
                        not (value.keys() - {'summary', 'artifact_refs', 'provenance_ids'}),
                        'contract_violation', 'PTC 阶段必须返回摘要和引用')
        finally:
            INVOCATION.reset(token)

        with session_factory()() as s:
            plan, task, run = guard(s, owner, settle=True)
            call = s.get(ToolInvocation, call_id)
            from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
            from finance_multiagent.shared.ids import decode_id
            if node.kind == "tool":
                record = s.get(ProvenanceRecord, decode_id("prv", value["provenance_id"]))
                require(record and record.invocation_id == call_id and record.task_run_id == run.id
                        and record.plan_id == plan.id, "provenance_write_failed", "分支证据归属不匹配")
                call.provenance_ids = [value["provenance_id"]]
            call.status, call.completed_at, call.result = "succeeded", now(), {"result": value}
            budget.settle(s, plan.id, "tool_calls", logical, 1)
            root.emit(s, plan.id, "invocation.succeeded", {"invocation_id": str(call_id), "task_id": str(task.id)})
            if node.kind=="tool" and value.get("status")=="unavailable":
                finish(s,owner,None,error="data_unavailable")
            else:
                finish(s, owner, call.result)
            s.commit()
    except Exception as exc:
        with session_factory()() as s:
            try:
                plan, task, run = guard(s, owner, settle=True)
                reason = getattr(exc, "code", "execution_failed")
                if reason in {"quota_exceeded","budget_exceeded"}:
                    budget.pending_extension(s,plan,exc.details)
                if owner.get("sandbox_id"):
                    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
                    from finance_multiagent.infrastructure.persistence.program_queue import change
                    sandbox = s.get(SandboxExecution, owner["sandbox_id"])
                    if sandbox and sandbox.status == "reserved" and sandbox.task_run_id == run.id:
                        stopped = task.status == "CANCELLING" or plan.execution_status == "CANCELLING"
                        state = "cancelled" if stopped else "interrupted" if plan.pause_requested else "failed"
                        change(s, sandbox, state, reason)
                    if plan.pause_requested and reason == "permission_denied":
                        reason = "sandbox_interrupted"
                if call_id:
                    call = s.get(ToolInvocation, call_id)
                    known_failure = reason in {'unknown_tool', 'forbidden', 'invalid_argument', 'contract_violation'}
                    call.status = "failed" if known_failure else "unknown"
                    call.error = reason
                    if known_failure:
                        call.completed_at = now()
                        budget.settle(s, plan.id, "tool_calls", call.logical_call_id, 1)
                        finish(s, owner, None, error=reason)
                    elif task.status != "CANCELLING":
                        run.ended_at, run.status, run.lease_expires_at = now(), "interrupted", None
                        graph.transition(s, task, "RECOVERING")
                        graph.transition(s, task, "WAITING", "unknown_call")
                elif task.status == "RUNNING" and unresolved(s, task):
                    run.status, run.ended_at, run.lease_expires_at = "interrupted", now(), None
                    graph.transition(s, task, "RECOVERING")
                    graph.transition(s, task, "WAITING", "unknown_call")
                elif reason == "agent_waiting" and task.status == "RUNNING":
                    run.status, run.ended_at, run.lease_expires_at = "waiting", now(), None
                    run.checkpoint_id = (exc.details or {}).get("checkpoint")
                    wait_ref = (exc.details or {}).get("wait_ref") or ""
                    graph.transition(s, task, "WAITING", "tool_approval" if wait_ref.startswith("tool-approval:") else "dependencies")
                elif reason in {"quota_exceeded", "budget_exceeded", "capability_unavailable", "permission_denied",
                                "context_overflow","context_pending_call","source_authorization_required",
                                "sandbox_export_pending", "sandbox_output_missing", "sandbox_interrupted",
                                "sandbox_unavailable", "sandbox_start_unconfirmed", "sandbox_stop_unconfirmed",
                                "sandbox_nested_export_pending"} and task.status == "RUNNING":
                    run.status, run.ended_at, run.lease_expires_at = "waiting", now(), None
                    retry_reason = "sandbox_interrupted" if reason in {"sandbox_unavailable","sandbox_start_unconfirmed",
                                                                      "sandbox_stop_unconfirmed","sandbox_nested_export_pending"} else reason
                    graph.transition(s, task, "WAITING", retry_reason)
                else:
                    finish(s, owner, None, error=reason)
                s.commit()
            except DomainError:
                s.rollback()
        if not isinstance(exc, DomainError):
            log.error('Branch dispatch failed for %s (%s)', owner['task_id'], type(exc).__name__)
    finally:
        done.set()
        heartbeat.join()

