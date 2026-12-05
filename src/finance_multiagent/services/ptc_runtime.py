"""Execute committed PTC and Python stages under the research lease."""
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import sleep

from jsonschema import ValidationError as SchemaError, validate
from referencing import Registry
from sqlalchemy import func, select

from finance_multiagent.db.execution import ToolInvocation
from finance_multiagent.db.models import Connector, ProvenanceRecord
from finance_multiagent.db.sandbox import SandboxExecution
from finance_multiagent.db.session import session_factory
from ..core.domain import DomainError
from ..core.ids import decode_id, new_uuid
from finance_multiagent.services import execution_budget as budget, root_execution as root
from finance_multiagent.services import sandbox_client as broker, sandbox_store as store
from ..core.clock import now
from finance_multiagent.services.execution_context import INVOCATION
from finance_multiagent.services.sandbox_contract import (
    MAX_CALLS, MAX_INFLIGHT, PYTHON_TOOL, RESULT_BYTES, CallFrame, Program, PythonProgram, Result, policy,
)
from finance_multiagent.services.task_graph import digest, require

log = logging.getLogger(__name__)
NEEDS_RETRY = {"sandbox_export_pending", "sandbox_unavailable", "sandbox_interrupted", "sandbox_start_unconfirmed",
               "sandbox_stop_unconfirmed", "sandbox_nested_export_pending"}
HOLDS_OUTPUT = {"sandbox_export_pending", "sandbox_output_missing"}
STAGE = "ptc.stage"


def approved_tools():
    return {name.strip() for name in os.getenv("FMA_S4_READ_TOOLS", "").split(",") if name.strip()}


def grants(session, plan, program, available):
    from finance_multiagent.services.subagent_tools import permitted, remote_tools

    blocked = plan.orchestration["constraints"].get("no_code")
    require(not blocked and "javascript" in available, "capability_unavailable", "本次研究的 PTC 沙箱不可用")
    approved = approved_tools()
    catalog = remote_tools(session, plan) if set(program.tools) - {PYTHON_TOOL} else {}
    entries = {}
    for name in program.tools:
        if name == PYTHON_TOOL:
            require("python" in available and permitted(plan, name), "permission_denied", "Python 计算未授权")
            entries[name] = digest({"schema":PythonProgram.model_json_schema(), "image":available["python"]})
            continue
        selected = catalog.get(name)
        require(name in approved and selected, "permission_denied", "本研究未获准调用该 PTC 数据工具")
        view, schema = selected
        connector = session.scalar(select(Connector).where(Connector.name == view.server_id))
        require(connector and connector.transport != "internal", "permission_denied", "PTC 只允许获准的只读数据入口")
        entries[name] = digest({"schema":schema["input_schema"],"connector":str(connector.id),
                                "endpoint":connector.endpoint,"authorization":connector.auth_ref,
                                "headers":connector.headers_json,"transport":connector.transport})
    return entries


def manifest(session, plan, task, program, arguments, refs, language):
    available = broker.images()
    require(language in available and not plan.orchestration["constraints"].get("no_code"),
            "capability_unavailable", "本研究的程序沙箱不可用")
    rules = grants(session, plan, program, available) if language == "javascript" else {}
    require(not (program.parameters.keys() & arguments.keys()), "invalid_argument", "程序参数与绑定输入重名")
    frozen = store.bindings(session, plan, refs)
    config = {"task":str(task.id), "version":task.task_version, "program":program.fingerprint_fields(),
              "arguments":arguments, "frozen":frozen, "image":available[language], "contracts":rules, "sdk":1,
              "fresh":bool(plan.orchestration["constraints"].get("fresh"))}
    return digest(config), frozen, rules, available[language]


def validate_stage(session, plan, node):
    require(node.program is not None, "capability_unavailable", "PTC 阶段缺少程序")
    return digest(grants(session, plan, node.program, broker.images()))


def authorize_node(session, plan, node):
    if node.kind == "ptc":
        require(node.program is not None, "contract_violation", "PTC 节点必须提交 program")
        validate_stage(session, plan, node)
    else:
        from finance_multiagent.services.branch_runtime import tool_for
        tool_for(session, plan, node)


def next_ticket(session, plan, task, program, arguments, *, language, logical, run=None, parent=None, refs=()):
    stage_hash, frozen, contracts, image = manifest(session, plan, task, program, arguments,
                                                   refs, language)
    row = store.prior(session, task, logical)
    if row and row.stage_hash != stage_hash:
        raise DomainError("input_fingerprint_mismatch", "阶段程序、材料、授权或镜像发生变化")
    if row and row.status in {"reserved", "running"} and (run is None or row.task_run_id != run.id):
        from finance_multiagent.services.sandbox_client import stop
        try:
            state = broker.inspect(row.id)
            if state and state["status"] == "exited" and not state["error"]:
                store.change(session, row, "export_pending")
            else:
                stop(row.id)
                store.change(session, row, "interrupted", "sandbox_interrupted")
        except DomainError as exc:
            raise DomainError("sandbox_unavailable", "上次沙箱尚未核实停止") from exc
    if row and row.status in {"succeeded", "export_pending"}:
        return row, frozen
    if row and row.status == "failed":
        raise DomainError(row.error or "sandbox_program_failed", "该阶段已失败，须重新规划")
    store.lock_capacity(session)
    if row is None or row.status in {"interrupted", "cancelled"}:
        require(store.queued_count(session) < store.setting("QUEUE_SIZE", 32, 512),
                "sandbox_capacity", "沙箱执行队列已满")
        row = store.enqueue(session, task, language, logical, stage_hash, program, contracts, image,
                            run=run, parent=parent)
    if row.status == "queued":
        store.reserve(session, row)
    return row, frozen


def prepare_stage(session, plan, task, node, arguments):
    return next_ticket(session, plan, task, node.program, arguments, language="javascript", logical=STAGE,
                       refs=node.program.input_refs)


def scope(session, owner, row_id=None, *, settle=False):
    from finance_multiagent.services.branch_runtime import guard

    plan, task, run = guard(session, owner, settle=settle)
    row = session.get(SandboxExecution, row_id, populate_existing=True) if row_id else None
    if row_id:
        require(row and row.task_id == task.id and row.task_version == run.task_version,
                "stale_execution", "程序执行不属于当前任务版本")
    return plan, task, run, row


def remaining(session, plan, row):
    account = budget.account(session, plan.id, "execution_ms")
    secs = policy(row.language).seconds
    if account.limit_amount is not None:
        elapsed = (now() - plan.active_since).total_seconds() if plan.active_since else 0
        secs = min(secs, float(account.limit_amount - account.spent)/1000 - elapsed)
    if row.parent_id:
        parent = session.get(SandboxExecution, row.parent_id)
        secs = min(secs, (parent.deadline - now()).total_seconds())
    require(secs > 0, "quota_exceeded", "剩余执行时长不足")
    return secs


def source(session, plan, task, run, row, program):
    from finance_multiagent.services.plan_executor import write_artifact

    if not row.source_ref:
        row.source_ref = write_artifact(session, plan, task, run, f"sandbox/{row.id}/source",
                                        program.code.encode(), kind="file", mime="text/plain")


def launch(owner, row_id, program, arguments, frozen):
    with session_factory()() as s:
        plan, task, run, row = scope(s, owner, row_id)
        from finance_multiagent.provenance.evidence import run_content
        material = [arguments, frozen, row.result]
        require(run_content(s, run, material) == material, "source_authorization_required", "沙箱冻结材料已失去授权")
        if row.status in {"export_pending", "succeeded"}:
            return row
        require(row.status == "reserved" and row.task_run_id == run.id, "stale_execution", "执行票据未领取")
        try:
            refs, files = store.materialize(s, plan, frozen)
            source(s, plan, task, run, row, program)
        except (OSError, ValueError) as exc:
            raise DomainError("sandbox_input_unavailable", "无法冻结沙箱输入") from exc
        row.started_at = now()
        row.deadline = row.started_at + timedelta(seconds=remaining(s, plan, row))
        store.change(s, row, "running")
        s.commit()
    broker.request("POST", f"executions/{row.id}", payload={"language":row.language,
        "image":row.configuration["image"],"fingerprint":row.stage_hash,"deadline":row.deadline.timestamp(),
        "code":program.code,"inputs":{**program.parameters, **arguments},"materials":refs,"files":files,
        "outputs":row.configuration["required_outputs"],"contracts":row.configuration["contracts"]})
    return row


def check_access(session, owner, plan, task, row):
    require(not plan.orchestration["constraints"].get("no_code"), "permission_denied", "研究已撤销代码权限")
    if row.language == "javascript" or row.parent_id:
        stage = session.get(SandboxExecution, row.parent_id) if row.parent_id else row
        program = Program.model_validate(task.brief["program"])
        require(grants(session, plan, program, broker.images()) == stage.configuration["contracts"],
                "permission_denied", "PTC 阶段的授权契约已变更")
    else:
        from finance_multiagent.services.subagent_tools import task_scope, live_tools
        plan, _, _, instance, _, _ = task_scope(session, owner)
        require(PYTHON_TOOL in live_tools(session, plan, instance), "permission_denied", "定量角色的 Python 授权已撤回")


def authorize_tick(owner, row):
    with session_factory()() as s:
        plan, task, _, current = scope(s, owner, row.id)
        budget.check_time(s, plan)
        check_access(s, owner, plan, task, current)


def drive(owner, row, program, registry):
    pool = ThreadPoolExecutor(max_workers=MAX_INFLIGHT, thread_name_prefix="ptc-tool") if row.language == "javascript" else None
    pending = {}
    try:
        while True:
            authorize_tick(owner, row)
            observed = broker.inspect(row.id)
            require(observed, "sandbox_interrupted", "沙箱运行记录已中断")
            if observed["status"] == "exited":
                if observed.get("error"):
                    raise DomainError(observed["error"], "沙箱程序未成功结束")
                require(not pending, "unknown_call", "阶段结束时仍有未结算工具调用")
                return observed
            require(now() < row.deadline + timedelta(seconds=2), "sandbox_timeout", "沙箱执行时限已到")
            for raw in observed.get("calls", ()):
                frame = CallFrame.model_validate(raw)
                if frame.request_id not in pending:
                    pending[frame.request_id] = pool.submit(answer, owner, row.id, program, frame, registry)
            for ident, future in list(pending.items()):
                if future.done():
                    response = future.result()
                    broker.request("POST", f"executions/{row.id}/calls/{ident}", payload=response)
                    del pending[ident]
            sleep(.15)
    finally:
        if pool:
            pool.shutdown(wait=False, cancel_futures=True)


def evidence_for(session, stage):
    prefix = sdk_prefix(stage)
    return list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == stage.plan_id,
        ToolInvocation.logical_call_id.startswith(prefix), ToolInvocation.status == "succeeded")))


def publish(owner, row, snapshot):
    from finance_multiagent.services.branch_runtime import unresolved

    require(snapshot and "result" in snapshot, "sandbox_export_pending", "隔离产物暂不可读取")
    result = Result.model_validate(snapshot["result"]).model_dump(exclude_none=True)
    content, absent = store.verified_outputs(row, snapshot)
    with session_factory()() as s:
        plan, task, run, row = scope(s, owner, row.id)
        check_access(s, owner, plan, task, row)
        if row.language == "javascript":
            require(not unresolved(s, task), "unknown_call", "工具调用结果仍待核查")
        calls = evidence_for(s, row) if row.language == "javascript" else []
        result["provenance_ids"] = sorted({ref for call in calls for ref in call.provenance_ids})
        result["evidence_ids"] = sorted({ref for call in calls for ref in (call.result or {}).get("evidence_ids",[])})
        try:
            result = store.write_outputs(s, plan, task, run, row, result, content)
        except DomainError:
            raise
        except Exception as exc:
            raise DomainError("sandbox_export_pending", "必要产物待保存", retryable=True) from exc
        if absent:
            result["missing"] += [f"缺少必要产物 {name}" for name in absent]
        row.result = result
        store.change(s, row, "export_pending" if absent else "succeeded",
                     "sandbox_output_missing" if absent else None)
        s.commit()
    if absent:
        raise DomainError("sandbox_output_missing", "沙箱未生成全部必要产物")
    release(row.id)
    return result


def release(identity):
    try:
        broker.release(identity)
    except DomainError:
        log.warning("Broker cleanup deferred for %s", identity)


def execute(owner, row_id, program, arguments, frozen, registry):
    row = None
    captured = False
    try:
        row = launch(owner, row_id, program, arguments, frozen)
        if row.status == "succeeded":
            return row.result
        captured = row.status == "export_pending"
        snapshot = broker.inspect(row.id) if captured else drive(owner, row, program, registry)
        require(snapshot and snapshot.get("result"), "sandbox_export_pending", "必要产物待恢复")
        captured = True
        if row.language == "javascript":
            with session_factory()() as s:
                child = s.scalar(select(SandboxExecution).where(SandboxExecution.parent_id == row.id,
                        SandboxExecution.status == "export_pending").limit(1))
            if child:
                if child.error == "sandbox_output_missing":
                    raise DomainError("sandbox_output_missing", "嵌套 Python 未生成必要产物")
                captured = False
                raise DomainError("sandbox_nested_export_pending", "嵌套产物待恢复后重新编排")
        return publish(owner, row, snapshot)
    except DomainError as exc:
        try:
            if not captured:
                broker.stop(row_id)
        except DomainError:
            # Keep the capacity lease until a stop can be confirmed.
            raise DomainError("sandbox_stop_unconfirmed", "沙箱终止尚待核查") from exc
        with session_factory()() as s:
            plan, task, _, record = scope(s, owner, row_id, settle=True)
            if record.status not in {"succeeded", "failed", "cancelled", "interrupted"}:
                cancelled = task.status == "CANCELLING" or plan.execution_status == "CANCELLING"
                if cancelled:
                    state = "cancelled"
                elif captured and exc.code not in {"unknown_call", "permission_denied"}:
                    state = "export_pending"
                else:
                    state = "interrupted" if exc.code in NEEDS_RETRY or plan.pause_requested else "failed"
                code = ("sandbox_export_pending" if state == "export_pending" and exc.code not in HOLDS_OUTPUT
                        else exc.code)
                record.retry_after = now() + timedelta(seconds=2) if code == "sandbox_export_pending" else None
                store.change(s, record, state, code)
                s.commit()
                if code != exc.code:
                    raise DomainError(code, "必要产物待保存", retryable=True) from exc
        if not captured:
            release(row_id)
        raise


def execute_stage(owner, registry):
    with session_factory()() as s:
        _, task, run, row = scope(s, owner, owner["sandbox_id"])
        program = Program.model_validate(task.brief["program"])
        arguments = run.resolved_inputs["arguments"]
        frozen = run.resolved_inputs["sandbox_inputs"]
        row_id = row.id
    try:
        restore_python_outputs(owner)
    except DomainError as exc:
        if exc.code == "sandbox_export_pending":
            with session_factory()() as s:
                _, _, _, staged = scope(s, owner, row_id, settle=True)
                if staged.status == "reserved":
                    store.change(s, staged, "interrupted", exc.code)
                s.commit()
        raise
    return execute(owner, row_id, program, arguments, frozen, registry)


def sdk_prefix(row):
    return f"ptc:{row.task_id}:v{row.task_version}:{row.stage_hash[7:]}:"


def begin_call(session, owner, stage, program, frame):
    plan, task, run, row = scope(session, owner, stage)
    require(row.status == "running" and row.task_run_id == run.id and row.deadline > now()
            and frame.stage_id == row.id, "stale_execution", "工具请求脱离有效运行")
    live = grants(session, plan, program, broker.images())
    require(frame.tool_ref in live and live[frame.tool_ref] == row.configuration["contracts"].get(frame.tool_ref)
            == frame.schema_version, "permission_denied", "工具授权或契约已变化")
    logical = sdk_prefix(row) + digest(frame.request_id)[7:]
    fingerprint = digest(frame.arguments)
    prior = latest_call(session, row.plan_id, logical)
    if prior:
        require(prior.params_hash == fingerprint and prior.tool == frame.tool_ref, "idempotency_conflict",
                "调用标识已用于不同的参数")
        if prior.status == "succeeded":
            return plan, task, run, row, prior, False
        require(python_retryable(prior), "unknown_call", "该工具调用已有记录，禁止重复发送")
    used = session.scalar(select(func.count()).select_from(ToolInvocation).where(ToolInvocation.plan_id == row.plan_id,
                             ToolInvocation.logical_call_id.startswith(sdk_prefix(row))))
    require(used < MAX_CALLS, "quota_exceeded", "阶段已达到累计工具调用上限")
    budget.check_time(session, plan)
    attempt = prior.attempt + 1 if prior else 1
    budget.hold(session, plan.id, "tool_calls", charge(logical, attempt), 1)
    call = ToolInvocation(id=new_uuid(), workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
        logical_call_id=logical, tool=frame.tool_ref, params_hash=fingerprint, attempt=attempt, status="running",
        provenance_ids=[], created_at=now())
    session.add(call)
    root.emit(session, plan.id, "invocation.started", {"invocation_id":str(call.id), "task_id":str(task.id)})
    return plan, task, run, row, call, True


def returned(session, call):
    if not call.provenance_ids:
        from finance_multiagent.provenance.evidence import redact_result
        return redact_result(session, call.result, workspace=call.workspace_id)
    from finance_multiagent.data.registry import read_provenance_result

    ref, = call.provenance_ids
    record = session.get(ProvenanceRecord, decode_id("prv", ref))
    require(record and record.invocation_id == call.id and record.status in {"ok","empty","unavailable"},
            "provenance_write_failed", "工具结果未通过溯源校验")
    raw = read_provenance_result(session, record)
    if len(json.dumps(raw, ensure_ascii=False).encode()) > RESULT_BYTES:
        return {**call.result, "truncated":True, "error":"payload_too_large"}
    from finance_multiagent.provenance.evidence import refs_for
    refs = refs_for(session,record.id)
    return {"data":raw, "provenance_id":ref,"evidence_ids":refs,"status":record.status}


def settle_call(session, call, status, *, error=None):
    call.status, call.error, call.completed_at = status, error, now()
    budget.settle(session, call.plan_id, "tool_calls", charge(call.logical_call_id, call.attempt), 1)
    root.emit(session, call.plan_id, f"invocation.{status}", {"invocation_id":str(call.id)})


def charge(logical, attempt):
    return logical if attempt == 1 else f"{logical}:attempt:{attempt}"


def latest_call(session, plan_id, logical):
    return session.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == plan_id,
        ToolInvocation.logical_call_id == logical).order_by(ToolInvocation.attempt.desc()).limit(1))


def python_retryable(call):
    return call.tool == PYTHON_TOOL and call.status == "failed" and call.error == "sandbox_interrupted"


def gateway(owner, row_id, program, frame, registry):
    from finance_multiagent.services.subagent_tools import remote_tools

    with session_factory()() as s:
        plan, task, run, row, call, fresh = begin_call(s, owner, row_id, program, frame)
        if not fresh:
            return returned(s, call)
        if frame.tool_ref == PYTHON_TOOL:
            python = PythonProgram.model_validate(frame.arguments)
            require(set(python.input_refs) <= set(program.input_refs) | {
                ref for item in evidence_for(s,row)
                for ref in item.provenance_ids+(item.result or {}).get("evidence_ids",[])},
                "permission_denied", "Python 输入超出当前阶段的冻结材料与工具回执")
            view = None
        else:
            view, item = remote_tools(s, plan)[frame.tool_ref]
            try:
                validate(frame.arguments, item["input_schema"], registry=Registry())
            except SchemaError:
                raise DomainError("contract_violation", "工具参数不符合当前 Schema") from None
        s.commit()

    if view is None:
        return python_call(owner, call, python, parent=row, registry=registry)

    marker = INVOCATION.set(call.id)
    try:
        with session_factory()() as io:
            result = registry.call(io, connector_name=view.server_id, original_name=view.original_name,
                params=frame.arguments, workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
                turn_id=None, thread_id=plan.origin_thread_id, agent="leader", tool_call_id=str(call.id),
                fresh=bool(plan.orchestration["constraints"].get("fresh")))
        public = result.get("provenance_id")
        with session_factory()() as s:
            current, _, _, active = scope(s, owner, row_id, settle=True)
            record = s.get(ProvenanceRecord, decode_id("prv", public)) if public else None
            require(record and record.status in {"ok","empty","unavailable"} and record.invocation_id == call.id
                    and record.task_run_id == run.id and record.workspace_id == plan.workspace_id
                    and record.plan_id == plan.id, "provenance_write_failed", "工具结果缺少有效溯源")
            call = s.get(ToolInvocation, call.id)
            call.provenance_ids, call.result = [public], {"provenance_id":public,
                                                            "evidence_ids":result.get("evidence_ids",[]),
                                                            "status":record.status,
                                                            "result_artifact_ref":result.get("result_artifact_ref")}
            settle_call(s, call, "succeeded")
            s.commit()
            require(active.status == "running" and not current.pause_requested, "stale_execution", "阶段已结束")
            payload = returned(s, call)
        with session_factory()() as s:
            current, _, _, _ = scope(s, owner, row_id)
            require(grants(s, current, program, broker.images()).get(frame.tool_ref) == frame.schema_version,
                    "permission_denied", "工具结果到达时授权已失效")
        return payload
    except Exception as exc:
        with session_factory()() as s:
            root.locked(s, plan.id)
            entry = s.get(ToolInvocation, call.id)
            if entry.status == "running":
                entry.status, entry.error = "unknown", getattr(exc, "code", "upstream_unavailable")
                s.commit()
                raise DomainError("unknown_call", "外部调用结果待核实") from exc
        raise
    finally:
        INVOCATION.reset(marker)


def answer(owner, row_id, program, frame, registry):
    from pydantic import ValidationError

    try:
        payload = gateway(owner, row_id, program, frame, registry)
        return {"status":"ok", "result":payload}
    except (ValidationError, DomainError) as exc:
        return {"status":"error", "error":getattr(exc, "code", "contract_violation")}


def python_call(owner, call, program, *, parent=None, registry=None):
    try:
        while True:
            with session_factory()() as s:
                plan, task, run, _ = scope(s, owner)
                row, frozen = next_ticket(s, plan, task, program, {}, language="python", logical=call.logical_call_id,
                                          run=run, parent=parent, refs=program.input_refs)
                status, ident = row.status, row.id
                s.commit()
            if status == "failed":
                raise DomainError("sandbox_capacity", "等待沙箱资源超时")
            if status != "queued":
                break
            sleep(.25)
        result = execute(owner, ident, program, {}, frozen, registry)
        with session_factory()() as s:
            scope(s, owner, settle=True)
            entry = s.get(ToolInvocation, call.id)
            entry.result = result
            settle_call(s, entry, "succeeded")
            s.commit()
        return result
    except DomainError as exc:
        with session_factory()() as s:
            root.locked(s, call.plan_id)
            entry = s.get(ToolInvocation, call.id)
            if entry.status == "running":
                settle_call(s, entry, "failed", error=exc.code)
                s.commit()
        raise


def restore_python_outputs(owner):
    with session_factory()() as s:
        _, task, run, _ = scope(s, owner)
        rows = list(s.scalars(select(SandboxExecution).where(SandboxExecution.task_id == task.id,
            SandboxExecution.task_version == run.task_version, SandboxExecution.language == "python",
            SandboxExecution.status.in_(["export_pending","succeeded"])).order_by(SandboxExecution.queued_at)))
    for row in rows:
        with session_factory()() as s:
            plan, task, _, _ = scope(s, owner, row.id)
            call = latest_call(s, plan.id, row.logical_id)
            if not call or call.status == "succeeded":
                continue
            require(python_retryable(call) or call.error == "sandbox_export_pending",
                    "sandbox_output_missing", "已有 Python 输出需要主 Agent 核查")
            if task.kind == "agent":
                from .subagent_tools import live_tools, task_scope
                plan, _, _, instance, _, _ = task_scope(s, owner)
                require(PYTHON_TOOL in live_tools(s, plan, instance), "permission_denied", "Python 计算授权已失效")
            else:
                # Recheck the authorization and image of the currently approved JS program.
                current = Program.model_validate(task.brief["program"])
                require(PYTHON_TOOL in grants(s, plan, current, broker.images()), "permission_denied", "Python 计算授权已失效")
            from finance_multiagent.provenance import evidence
            refs = [*row.configuration["input_refs"], *evidence.material_refs(row.result)]
            evidence.require_receipts(s, evidence.source_receipts(s, refs, plan.workspace_id))
        try:
            result = row.result if row.status == "succeeded" else publish(owner, row, broker.inspect(row.id))
        except (DomainError, TypeError, KeyError, OSError) as exc:
            if isinstance(exc, DomainError) and exc.code in {"sandbox_output_missing", "permission_denied", "stale_execution"}:
                raise
            raise DomainError("sandbox_export_pending", "Python 必要产物仍待保存", retryable=True) from exc
        with session_factory()() as s:
            scope(s, owner, row.id)
            entry = s.get(ToolInvocation, call.id)
            entry.result = result
            settle_call(s, entry, "succeeded")
            s.commit()


def reconcile_expired(session, task, run, calls):
    """A local calculation can be retried after confirming that its old container stopped."""
    active = list(session.scalars(select(SandboxExecution).where(SandboxExecution.task_run_id == run.id,
        SandboxExecution.status.in_(["queued","reserved","running"]))))
    safely_stopped = True
    for row in active:
        try:
            durable = broker.inspect(row.id) if row.status == "running" else None
            if durable and durable["status"] == "exited" and not durable["error"]:
                store.change(session, row, "export_pending", "sandbox_export_pending")
            else:
                broker.stop(row.id)
                store.change(session, row, "cancelled" if task.status == "CANCELLING" else "interrupted",
                             "sandbox_interrupted")
        except DomainError:
            safely_stopped = False
    if safely_stopped:
        for call in calls:
            if call.tool == PYTHON_TOOL:
                settle_call(session, call, "failed", error="sandbox_interrupted")
            elif call.logical_call_id.startswith("ptc:"):
                verify_completed_call(session, call)
        return [call for call in calls if call.status in {"running","unknown"}], True
    return calls, False


def verify_completed_call(session, call):
    from finance_multiagent.data.registry import read_provenance_result

    receipts = list(session.scalars(select(ProvenanceRecord).where(ProvenanceRecord.invocation_id == call.id,
          ProvenanceRecord.plan_id == call.plan_id, ProvenanceRecord.workspace_id == call.workspace_id,
          ProvenanceRecord.task_run_id == call.task_run_id, ProvenanceRecord.status.in_(["ok","empty","unavailable"])).limit(2)))
    if len(receipts) != 1:
        return
    record = receipts[0]
    try:
        read_provenance_result(session, record)
    except DomainError:
        return
    from ..core.ids import encode_id
    ref = encode_id("prv", record.id)
    call.provenance_ids = [ref]
    call.result = {"provenance_id": ref, "result_artifact_ref": record.result_artifact_ref}
    settle_call(session, call, "succeeded")
