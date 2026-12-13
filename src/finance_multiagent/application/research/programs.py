"""Execute committed PTC and Python stages under the research lease."""
import json
import logging
from datetime import timedelta
from time import sleep

from jsonschema import ValidationError as SchemaError, validate
from referencing import Registry
from sqlalchemy import func, select

from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import Connector
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.research import budget as budget
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.runtime import sandbox as broker
from finance_multiagent.application.research import program_materials as store
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.ownership import INVOCATION
from finance_multiagent.harness.ports.sandbox import MAX_CALLS
from finance_multiagent.harness.ports.sandbox import PYTHON_TOOL
from finance_multiagent.harness.ports.sandbox import RESULT_BYTES
from finance_multiagent.harness.ports.sandbox import Program
from finance_multiagent.harness.ports.sandbox import PythonProgram
from finance_multiagent.harness.ports.sandbox import Result
from finance_multiagent.infrastructure.sandbox.wire import policy
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest

log = logging.getLogger(__name__)
NEEDS_RETRY = {"sandbox_export_pending", "sandbox_unavailable", "sandbox_interrupted", "sandbox_start_unconfirmed",
               "sandbox_stop_unconfirmed", "sandbox_nested_export_pending"}
HOLDS_OUTPUT = {"sandbox_export_pending", "sandbox_output_missing"}
STAGE = "ptc.stage"


from finance_multiagent.application.sources.contracts import approved_tools


def grants(session, plan, program, available):
    from finance_multiagent.application.research.agent_tools import permitted
    from finance_multiagent.application.research.agent_tools import remote_tools
    from finance_multiagent.application.workspaces.tools import SPECS

    blocked = plan.orchestration["constraints"].get("no_code")
    require(not blocked and "javascript" in available, "capability_unavailable", "本次研究的 PTC 沙箱不可用")
    approved = approved_tools()
    catalog = remote_tools(session, plan) if set(program.tools) - set(SPECS) - {PYTHON_TOOL} else {}
    entries = {}
    for name in program.tools:
        from fnmatch import fnmatchcase
        require(not any(fnmatchcase(name, pattern) for pattern in plan.root_spec["tool_grant"].get("ask", [])),
                "approval_requires_direct", "需审批的工具请通过 Direct 调用，程序内部不能暂停审批")
        if name in SPECS:
            require(permitted(plan, name), "permission_denied", "PTC 核心工具已撤权")
            require(name != "bash" or "bash" in available, "capability_unavailable", "Bash 沙箱不可用")
            entries[name] = digest({"schema": SPECS[name][1].model_json_schema(),
                                    "image": available.get("bash") if name == "bash" else None})
            continue
        if name == PYTHON_TOOL:
            raise DomainError("capability_unavailable", "python.execute 已停用，请改用 bash；旧阶段需重新规划")
        selected = catalog.get(name)
        require(name in approved and selected and permitted(plan, name), "permission_denied", "本研究未获准调用该 PTC 数据工具")
        view, schema = selected
        connector = session.scalar(select(Connector).where(Connector.name == view.server_id))
        require(connector and connector.transport != "internal", "permission_denied", "PTC 只允许获准的只读数据入口")
        entries[name] = digest({"schema":schema["input_schema"],"connector":str(connector.id),
                                "endpoint":connector.endpoint,"authorization":connector.auth_ref,
                                "headers":connector.headers_json,"transport":connector.transport})
    return entries


def manifest(session, plan, task, program, arguments, refs, language):
    available = broker().images()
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
    return digest(grants(session, plan, node.program, broker().images()))


def authorize_node(session, plan, node):
    if node.kind == "ptc":
        require(node.program is not None, "contract_violation", "PTC 节点必须提交 program")
        validate_stage(session, plan, node)
    else:
        from finance_multiagent.application.research.branches import tool_for
        tool_for(session, plan, node)


def next_ticket(session, plan, task, program, arguments, *, language, logical, run=None, parent=None, refs=()):
    stage_hash, frozen, contracts, image = manifest(session, plan, task, program, arguments,
                                                   refs, language)
    row = store.prior(session, task, logical)
    if row and row.stage_hash != stage_hash:
        raise DomainError("input_fingerprint_mismatch", "阶段程序、材料、授权或镜像发生变化")
    if row and row.status in {"reserved", "running"} and (run is None or (row.task_run_id or row.plan_run_id) != run.id):
        from finance_multiagent.application.runtime import sandbox
        stop = sandbox().stop
        try:
            state = broker().inspect(row.id)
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


from finance_multiagent.application.research.ownership import owned_scope as scope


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
    from finance_multiagent.application.delivery.artifacts import write_artifact

    if not row.source_ref:
        row.source_ref = write_artifact(session, plan, task, run, f"sandbox/{row.id}/source",
                                        program.code.encode(), kind="file", mime="text/plain")


def launch(owner, row_id, program, arguments, frozen):
    with session_factory()() as s:
        plan, task, run, row = scope(s, owner, row_id)
        from finance_multiagent.application.provenance.evidence import run_content
        material = [arguments, frozen, row.result]
        require(run_content(s, run, material) == material, "source_authorization_required", "沙箱冻结材料已失去授权")
        if row.status in {"export_pending", "succeeded"}:
            return row
        require(row.status == "reserved" and (row.task_run_id or row.plan_run_id) == run.id, "stale_execution", "执行票据未领取")
        try:
            refs, files = store.materialize(s, plan, frozen)
            source(s, plan, task, run, row, program)
        except (OSError, ValueError) as exc:
            raise DomainError("sandbox_input_unavailable", "无法冻结沙箱输入") from exc
        row.started_at = now()
        row.deadline = row.started_at + timedelta(seconds=remaining(s, plan, row))
        store.change(s, row, "running")
        s.commit()
    broker().request("POST", f"executions/{row.id}", payload={"language":row.language,
        "image":row.configuration["image"],"fingerprint":row.stage_hash,"deadline":row.deadline.timestamp(),
        "code":program.code,"inputs":{**program.parameters, **arguments},"materials":refs,"files":files,
        "outputs":row.configuration["required_outputs"],"contracts":row.configuration["contracts"]})
    return row


def check_access(session, owner, plan, task, row):
    require(not plan.orchestration["constraints"].get("no_code"), "permission_denied", "研究已撤销代码权限")
    if row.logical_id.startswith("program:"):
        from finance_multiagent.application.compat.profiles import profile_for_plan
        from finance_multiagent.application.research.agent_tools import task_scope
        from finance_multiagent.application.research.agent_tools import live_tools
        profile = profile_for_plan(plan)
        if "task_id" in owner:
            _, _, _, instance, _, _ = task_scope(session, owner)
            current = live_tools(session, plan, instance)
            require(profile.child_ptc and "execute_code" in current and
                    set(row.configuration["contracts"]) <= current.keys(), "permission_denied", "程序授权已撤回")
        else:
            require(profile.ptc, "permission_denied", "主 Agent 程序权限已撤回")
    if row.language == "javascript" or row.parent_id:
        stage = session.get(SandboxExecution, row.parent_id) if row.parent_id else row
        program = Program.model_validate(stage.configuration.get("program") or task.brief["program"])
        require(grants(session, plan, program, broker().images()) == stage.configuration["contracts"],
                "permission_denied", "PTC 阶段的授权契约已变更")
    else:
        from finance_multiagent.application.research.agent_tools import task_scope
        from finance_multiagent.application.research.agent_tools import live_tools
        plan, _, _, instance, _, _ = task_scope(session, owner)
        require(PYTHON_TOOL in live_tools(session, plan, instance), "permission_denied", "定量角色的 Python 授权已撤回")


def authorize_tick(owner, row):
    with session_factory()() as s:
        plan, task, _, current = scope(s, owner, row.id)
        budget.check_time(s, plan)
        check_access(s, owner, plan, task, current)


def drive(owner, row, program, registry):
    from finance_multiagent.harness.runtime.programs import drive as observe, ProgramSnapshot
    snapshot = ProgramSnapshot(row.id, row.language, row.deadline, row.status, row.result)
    return observe(snapshot, broker=broker(), authorize=lambda _row: authorize_tick(owner, row),
                   answer=lambda frame: answer(owner, row.id, program, frame, registry))


def evidence_for(session, stage):
    prefix = sdk_prefix(stage)
    return list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == stage.plan_id,
        ToolInvocation.logical_call_id.startswith(prefix), ToolInvocation.status == "succeeded")))


def publish(owner, row, snapshot):
    from finance_multiagent.application.research.branches import unresolved

    require(snapshot and "result" in snapshot, "sandbox_export_pending", "隔离产物暂不可读取")
    result = Result.model_validate(snapshot["result"]).model_dump(exclude_none=True)
    content, absent = store.verified_outputs(row, snapshot)
    with session_factory()() as s:
        plan, task, run, row = scope(s, owner, row.id)
        check_access(s, owner, plan, task, row)
        if row.language == "javascript":
            if not row.plan_run_id:
                outstanding = unresolved(s, task)
                if row.logical_id.startswith("program:"):
                    enclosing = latest_call(s, plan.id, row.logical_id)
                    require(enclosing and enclosing.tool == "execute_code" and enclosing.status == "running"
                            and enclosing.workspace_id == row.workspace_id
                            and enclosing.task_run_id == row.task_run_id and enclosing.plan_run_id is None,
                            "unknown_call", "程序外层调用身份或状态待核查")
                    # The enclosing call settles only after publication. Match the
                    # captured stage's original run, including on a resumed task.
                    outstanding = [call for call in outstanding if call.id != enclosing.id]
                require(not outstanding, "unknown_call", "工具调用结果仍待核查")
            pending = s.scalar(select(ToolInvocation.id).where(ToolInvocation.plan_id == plan.id,
                ToolInvocation.logical_call_id.startswith(sdk_prefix(row)), ToolInvocation.status.in_(["running", "unknown"])))
            require(not pending, "unknown_call", "程序内部调用尚待核查")
        calls = evidence_for(s, row) if row.language == "javascript" else []
        result["provenance_ids"] = sorted({ref for call in calls for ref in call.provenance_ids})
        result["evidence_ids"] = sorted({ref for call in calls for ref in (call.result or {}).get("evidence_ids",[])})
        facts = [fact for call in calls for fact in (call.result or {}).get("financial_facts", [])]
        if facts:
            result["financial_facts"] = facts[:16]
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
        broker().release(identity)
    except DomainError:
        log.warning("Broker cleanup deferred for %s", identity)


def execute(owner, row_id, program, arguments, frozen, registry):
    from finance_multiagent.harness.runtime.programs import ProgramLifecycle
    return ProgramLifecycle(ProgramOperations(owner, row_id, program, arguments, frozen, registry), broker()).execute(row_id)


class ProgramOperations:
    def __init__(self, owner, row_id, program, arguments, frozen, registry):
        self.owner, self.row_id, self.program = owner, row_id, program
        self.arguments, self.frozen, self.registry = arguments, frozen, registry
        self.row = None

    def launch(self):
        from finance_multiagent.harness.runtime.programs import ProgramSnapshot
        self.row = launch(self.owner, self.row_id, self.program, self.arguments, self.frozen)
        row = self.row
        return ProgramSnapshot(row.id, row.language, row.deadline, row.status, row.result)

    def drive(self):
        return drive(self.owner, self.row, self.program, self.registry)

    def pending_child(self):
        with session_factory()() as s:
            child = s.scalar(select(SandboxExecution).where(SandboxExecution.parent_id == self.row.id,
                    SandboxExecution.status == "export_pending").limit(1))
        return (child.error or "pending") if child else None

    def publish(self, snapshot):
        return publish(self.owner, self.row, snapshot)

    def release(self, row_id):
        release(row_id)

    def failure(self, row_id, exc, captured):
        with session_factory()() as s:
            plan, task, _, record = scope(s, self.owner, row_id, settle=True)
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
                    return code
        return exc.code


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
    require(row.status == "running" and (row.task_run_id or row.plan_run_id) == run.id and row.deadline > now()
            and frame.stage_id == row.id, "stale_execution", "工具请求脱离有效运行")
    live = grants(session, plan, program, broker().images())
    require(frame.tool_ref in live and live[frame.tool_ref] == row.configuration["contracts"].get(frame.tool_ref)
            == frame.schema_version, "permission_denied", "工具授权或契约已变化")
    logical = sdk_prefix(row) + digest(frame.request_id)[7:]
    from finance_multiagent.infrastructure.persistence.tool_receipts import latest
    from finance_multiagent.infrastructure.persistence.tool_receipts import begin
    prior = latest(session, row.plan_id, logical)
    if prior is None:
        used = session.scalar(select(func.count()).select_from(ToolInvocation).where(
            ToolInvocation.plan_id == row.plan_id, ToolInvocation.logical_call_id.startswith(sdk_prefix(row))))
        require(used < MAX_CALLS, "quota_exceeded", "阶段已达到累计工具调用上限")
    call, fresh = begin(session, plan, run, logical, frame.tool_ref, frame.arguments)
    require(fresh or call.status == "succeeded", "unknown_call", "该调用结果尚待核实，禁止重复发送")
    return plan, task, run, row, call, fresh


def returned(session, call):
    from finance_multiagent.application.workspaces.tools import SPECS
    if call.tool in SPECS:
        from finance_multiagent.application.provenance.evidence import require_receipts
        require_receipts(session, call.provenance_ids)
        return call.result
    if not call.provenance_ids:
        from finance_multiagent.application.provenance.evidence import redact_result
        return redact_result(session, call.result, workspace=call.workspace_id)
    from finance_multiagent.application.sources.service import read_provenance_result

    ref, = call.provenance_ids
    record = session.get(ProvenanceRecord, decode_id("prv", ref))
    require(record and record.invocation_id == call.id and record.status in {"ok","empty","unavailable"},
            "provenance_write_failed", "工具结果未通过溯源校验")
    raw = read_provenance_result(session, record)
    if len(json.dumps(raw, ensure_ascii=False).encode()) > RESULT_BYTES:
        return {**call.result, "truncated":True, "error":"payload_too_large"}
    from finance_multiagent.application.provenance.evidence import refs_for
    refs = refs_for(session,record.id)
    return {"data":raw, "provenance_id":ref,"evidence_ids":refs,"status":record.status,
            "financial_facts":(call.result or {}).get("financial_facts", []), "cache_hit":record.cache_hit}


def settle_call(session, call, status, *, error=None):
    from finance_multiagent.infrastructure.persistence.tool_receipts import finish
    finish(session, call, status, error=error)


# Compatibility exports point to the one ledger implementation.
from finance_multiagent.infrastructure.persistence.tool_receipts import charge
from finance_multiagent.infrastructure.persistence.tool_receipts import latest as latest_call


def python_retryable(call):
    return call.tool == PYTHON_TOOL and call.status == "failed" and call.error == "sandbox_interrupted"


def _execute_call(owner, row_id, program, frame, registry):
    from finance_multiagent.application.research.agent_tools import remote_tools
    from finance_multiagent.application.workspaces.tools import SPECS

    with session_factory()() as s:
        plan, task, run, row, call, fresh = begin_call(s, owner, row_id, program, frame)
        if not fresh:
            return returned(s, call)
        if frame.tool_ref in SPECS:
            SPECS[frame.tool_ref][1].model_validate(frame.arguments)
            references = set(frame.arguments.get("input_refs", []))
            if frame.arguments.get("ref"):
                references.add(frame.arguments["ref"])
            require(references <= set(program.input_refs) | {
                ref for item in evidence_for(s, row)
                for ref in item.provenance_ids + (item.result or {}).get("evidence_ids", [])},
                "permission_denied", "输入引用超出当前 PTC 阶段授权材料")
            view = None
        elif frame.tool_ref == PYTHON_TOOL:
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

    if frame.tool_ref in SPECS:
        from finance_multiagent.application.workspaces.tools import for_owner
        from finance_multiagent.harness.runtime.invocations import tool_call_id
        ident = tool_call_id.set(call.logical_call_id)
        invocation = INVOCATION.set(call.id)
        def stopped():
            try:
                authorize_tick(owner, row)
                return False
            except DomainError:
                return True
        try:
            selected = next(tool for tool in for_owner({**owner, "sandbox_id": row_id}, stop=stopped) if tool.name == frame.tool_ref)
            result = json.loads(selected.invoke(frame.arguments))
            with session_factory()() as session:
                scope(session, owner, row_id, settle=True)
                entry = session.get(ToolInvocation, call.id)
                entry.result, entry.provenance_ids = result, result.get("provenance_ids", [])
                settle_call(session, entry, "failed" if result.get("error") else "succeeded", error=result.get("error"))
                session.commit()
            return result
        finally:
            INVOCATION.reset(invocation)
            tool_call_id.reset(ident)
    if view is None:
        return python_call(owner, call, python, parent=row, registry=registry)

    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    marker = INVOCATION.set(call.id)
    root_marker = ROOT_OWNER.set(owner if row.plan_run_id else None)
    try:
        with session_factory()() as io:
            result = registry.call(io, connector_name=view.server_id, original_name=view.original_name,
                params=frame.arguments, workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=None if row.plan_run_id else run.id,
                turn_id=None, thread_id=plan.origin_thread_id, agent="leader", tool_call_id=str(call.id),
                fresh=bool(plan.orchestration["constraints"].get("fresh")))
        public = result.get("provenance_id")
        with session_factory()() as s:
            current, _, _, active = scope(s, owner, row_id, settle=True)
            record = s.get(ProvenanceRecord, decode_id("prv", public)) if public else None
            require(record and record.status in {"ok","empty","unavailable"} and record.invocation_id == call.id
                    and (record.task_run_id or record.plan_run_id) == run.id and record.workspace_id == plan.workspace_id
                    and record.plan_id == plan.id, "provenance_write_failed", "工具结果缺少有效溯源")
            call = s.get(ToolInvocation, call.id)
            call.provenance_ids, call.result = [public], {"provenance_id":public,
                                                            "evidence_ids":result.get("evidence_ids",[]),
                                                            "financial_facts":result.get("financial_facts",[]),
                                                            "status":record.status,
                                                            "result_artifact_ref":result.get("result_artifact_ref")}
            settle_call(s, call, "succeeded")
            s.commit()
            require(active.status == "running" and not current.pause_requested, "stale_execution", "阶段已结束")
            payload = returned(s, call)
        with session_factory()() as s:
            current, _, _, _ = scope(s, owner, row_id)
            require(grants(s, current, program, broker().images()).get(frame.tool_ref) == frame.schema_version,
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
        ROOT_OWNER.reset(root_marker)
        INVOCATION.reset(marker)


def gateway(owner, row_id, program, frame, registry):
    """Sandbox frames use the same Dispatcher/Gateway as model tool calls."""
    import asyncio
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    from finance_multiagent.harness.core.contracts import ToolCall
    from finance_multiagent.harness.tools.registry import ToolRegistry
    from finance_multiagent.harness.tools.registry import model_name
    from finance_multiagent.harness.tools.dispatcher import ToolDispatcher
    from finance_multiagent.harness.tools.gateway import ToolGateway
    from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
    from finance_multiagent.application.research.invocations import ExistingInvocationService
    from finance_multiagent.application.workspaces.tools import SPECS
    from finance_multiagent.application.research.agent_tools import remote_tools
    from finance_multiagent.application.research.agent_tools import task_scope
    from finance_multiagent.application.research.agent_tools import live_tools
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    with session_factory()() as session:
        plan, task, run, stage = scope(session, owner, row_id)
        check_access(session, owner, plan, task, stage)
        live = grants(session, plan, program, broker().images())
        require(frame.tool_ref in live and frame.schema_version == live[frame.tool_ref] ==
                stage.configuration["contracts"].get(frame.tool_ref), "permission_denied", "工具契约已变化")
        if "task_id" in owner and task.kind == "agent":
            _, _, _, instance, _, _ = task_scope(session, owner)
            require(frame.tool_ref in live_tools(session, plan, instance), "permission_denied", "子任务工具已撤权")
        if frame.tool_ref in SPECS:
            schema = SPECS[frame.tool_ref][1].model_json_schema()
        else:
            schema = remote_tools(session, plan)[frame.tool_ref][1]["input_schema"]
        user = (plan.root_spec or {}).get("initiator_id") or str(session.get(Workspace, plan.workspace_id).owner_id)
        context = RuntimeContext(RunContext(workspace_id=str(plan.workspace_id), user_id=user, run_id=str(run.id),
            namespace=str(stage.id), role="subagent" if "task_id" in owner else "main", caller_mode="ptc",
            depth=int("task_id" in owner), allowed_tools=frozenset(live), deadline=stage.deadline.timestamp()))
        logical = sdk_prefix(stage) + digest(frame.request_id)[7:]
    def invoke(arguments, context):
        return _execute_call(owner, row_id, program, frame, registry)
    def emit(event):
        with session_factory()() as session:
            plan, _, _, _ = scope(session, owner, row_id, settle=True)
            root.emit(session, plan.id, "harness." + event["type"],
                      {key: value for key, value in event.items() if key != "type"})
            session.commit()
    from dataclasses import replace
    if frame.tool_ref in SPECS:
        from finance_multiagent.harness.tools.workspace import tool_specs
        spec = next(item for item in tool_specs(None) if item.name == frame.tool_ref)
        spec = replace(spec, handler=invoke)
    else:
        from finance_multiagent.application.sources.contracts import source_spec
        spec = source_spec(frame.tool_ref, "Authorized sandbox tool", schema,
                           lambda args: invoke(args, context), receipt_policy="backend")
    def permission(ctx, tool, arguments):
        # This frame's application policy was checked above. _execute_call checks
        # the live lease and grants again before touching resources.
        return "allow" if (tool.resource_policy == "application" and tool.name == frame.tool_ref
                           and tool.name in live and arguments == frame.arguments) else "deny"
    async def dispatch():
        from finance_multiagent.infrastructure.persistence.session_logs import enabled as log_enabled
        dispatcher = ToolDispatcher(ToolRegistry([spec]), ToolGateway(permission=PermissionManager(permission),
            emit=emit, invocations=ExistingInvocationService(), transcript=emit if log_enabled() else None))
        return await dispatcher.execute(ToolCall(id=frame.request_id, name=model_name(frame.tool_ref),
                                                 arguments=frame.arguments, logical_id=logical), context)
    result = asyncio.run(dispatch())
    require(result.status == "ok", result.error or "tool_failed", "程序内部工具调用失败")
    return result.content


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
                from finance_multiagent.application.research.agent_tools import live_tools
                from finance_multiagent.application.research.agent_tools import task_scope
                plan, _, _, instance, _, _ = task_scope(s, owner)
                require(PYTHON_TOOL in live_tools(s, plan, instance), "permission_denied", "Python 计算授权已失效")
            else:
                # Recheck the authorization and image of the currently approved JS program.
                current = Program.model_validate(task.brief["program"])
                require(PYTHON_TOOL in grants(s, plan, current, broker().images()), "permission_denied", "Python 计算授权已失效")
            from finance_multiagent.application.provenance import evidence
            refs = [*row.configuration["input_refs"], *evidence.material_refs(row.result)]
            evidence.require_receipts(s, evidence.source_receipts(s, refs, plan.workspace_id))
        try:
            result = row.result if row.status == "succeeded" else publish(owner, row, broker().inspect(row.id))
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
            durable = broker().inspect(row.id) if row.status == "running" else None
            if durable and durable["status"] == "exited" and not durable["error"]:
                store.change(session, row, "export_pending", "sandbox_export_pending")
            else:
                broker().stop(row.id)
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
    from finance_multiagent.application.sources.service import read_provenance_result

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
    from finance_multiagent.shared.ids import encode_id
    ref = encode_id("prv", record.id)
    call.provenance_ids = [ref]
    call.result = {"provenance_id": ref, "result_artifact_ref": record.result_artifact_ref}
    settle_call(session, call, "succeeded")
