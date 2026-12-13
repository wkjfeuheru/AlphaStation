"""Execute and journal the four core tools, independent of agent role or mode."""
import json
import tempfile

from sqlalchemy import select

from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.runtime import shell as bash_runtime
from finance_multiagent.application.runtime import sandbox as sandbox_client
from finance_multiagent.harness.tools.workspace import BashProgram
from finance_multiagent.infrastructure.filesystem.archive import pack
from finance_multiagent.infrastructure.filesystem.archive import unpack
from finance_multiagent.application.provenance import evidence
from finance_multiagent.application.research import budget as budget
from finance_multiagent.application.workspaces import materials as materials
from finance_multiagent.infrastructure.filesystem.files import ProjectFiles
from finance_multiagent.infrastructure.filesystem.files import atomic_write
from finance_multiagent.infrastructure.filesystem.files import sha
from finance_multiagent.infrastructure.persistence.workspace_lock import workspace_lock


def _check(context):
    if context.stop():
        raise DomainError("cancelled", "执行已取消")
    with session_factory()() as session:
        _, _, execution = materials.project(session, context)
        if execution:
            budget.check_time(session, execution[0])


def _state(session, context, execution, receipts, key, *, charge=True):
    state = {"receipts": sorted(receipts)}
    if context.scope.startswith("turn:"):
        state["turn_id"] = context.scope.removeprefix("turn:")
    if execution:
        plan, _, run = execution
        state.update(plan_id=str(plan.id), run_id=str(run.id))
        if context.owner and context.owner.get("sandbox_id"):
            state["parent_execution_id"] = str(context.owner["sandbox_id"])
        from finance_multiagent.harness.runtime.ownership import INVOCATION
        if charge and INVOCATION.get() is None:
            budget.check_time(session, plan)
            identity = "core:" + context.scope + ":" + key
            budget.hold(session, plan.id, "tool_calls", identity, 1,
                        task_id=context.owner.get("task_id") if context.owner else None)
            budget.settle(session, plan.id, "tool_calls", identity, 1)
    return state


def _pending(session, context, current_key, fs, private):
    try:
        _recover_pending(session, context, current_key, fs, private)
    except Exception as error:
        raise DomainError("workspace_recovery_required", "Interrupted workspace operation could not be recovered") from error


def _recover_pending(session, context, current_key, fs, private):
    calls = session.scalars(select(WorkspaceToolCall).where(
        WorkspaceToolCall.workspace_id == context.workspace_id,
        WorkspaceToolCall.status.in_(["running", "prepared"]))).all()
    for call in calls:
        if call.scope == context.scope and call.call_key == current_key:
            continue
        if call.execution_id:
            bash_runtime().reconcile(call.execution_id)
        if call.status == "prepared":
            folder = private / "calls" / call.id.hex
            before = unpack((folder / "before.tar").read_bytes())
            after = unpack((folder / "after.tar").read_bytes())
            # Database publication and call success share a transaction. A
            # prepared orphan therefore has no committed new file index/artifact.
            # Roll back its filesystem effects without attributing late output to
            # a cancelled task or requiring the expired owner's lease.
            fs.abort(before, after, str(call.id))
        call.status = "failed"
        call.result = {"error": "sandbox_interrupted", "message": "上次执行已终止，未回写文件"}
    session.commit()


def execute(context, name, args):
    identity = tool_call_id.get()
    if not identity:
        raise DomainError("contract_violation", "核心工具调用缺少宿主身份")
    key = sha(str(identity).encode())
    signature = sha(json.dumps({"tool": name, "args": args}, sort_keys=True, ensure_ascii=False).encode())
    attempt = {}
    with workspace_lock(context.workspace_id, stop=context.stop):
        try:
            return _execute_locked(context, name, args, key, signature, attempt)
        except Exception as error:
            try:
                committed = _settle_failure(context, attempt.get("id"), error)
            except Exception as recovery:
                raise DomainError("workspace_recovery_required", "Workspace publication requires recovery") from recovery
            if committed is not None:
                return committed
            raise


def _settle_failure(context, ident, error):
    if ident is None:
        return None
    from dataclasses import replace
    with session_factory()() as session:
        call = session.get(WorkspaceToolCall, ident)
        if call is None or call.status == "failed":
            return None
        if call.status == "succeeded":
            # A lost commit acknowledgement must not undo a committed publication.
            evidence.require_receipts(session, call.state.get("receipts", []))
            return call.result
        if call.execution_id:
            bash_runtime().reconcile(call.execution_id)
        if call.status == "prepared":
            fs, private, _ = materials.project(session, replace(context, guard=lambda _: None))
            folder = private / "calls" / call.id.hex
            fs.abort(unpack((folder / "before.tar").read_bytes()),
                     unpack((folder / "after.tar").read_bytes()), str(call.id))
        call.status = "failed"
        call.result = {"error": getattr(error, "code", "core_tool_failed"),
                       "message": getattr(error, "message", "Core tool failed; publication was rolled back")}
        session.commit()
    return None


def recover_workspace(context):
    with workspace_lock(context.workspace_id, stop=context.stop):
        with session_factory()() as session:
            fs, private, _ = materials.project(session, context)
            _pending(session, context, "", fs, private)


def pending_for_plan(session, plan_id, run_id=None):
    statement = select(WorkspaceToolCall.id).where(
        WorkspaceToolCall.state["plan_id"].astext == str(plan_id),
        WorkspaceToolCall.status.in_(["running", "prepared"]))
    if run_id is not None:
        statement = statement.where(WorkspaceToolCall.state["run_id"].astext == str(run_id))
    return session.scalar(statement.limit(1)) is not None


def _execute_locked(context, name, args, key, signature, attempt):
    with session_factory()() as session:
        fs, private, execution = materials.project(session, context)
        _pending(session, context, key, fs, private)
        call = session.scalar(select(WorkspaceToolCall).where(
            WorkspaceToolCall.workspace_id == context.workspace_id, WorkspaceToolCall.scope == context.scope,
            WorkspaceToolCall.call_key == key))
        if call:
            if call.args_hash != signature:
                raise DomainError("idempotency_conflict", "同一次工具调用的参数发生变化")
            if call.status in {"running", "prepared"}:
                attempt["id"] = call.id
            evidence.require_receipts(session, call.state.get("receipts", []))
            if call.status in {"succeeded", "failed"}:
                return call.result
            if call.status == "running":
                if call.execution_id:
                    bash_runtime().reconcile(call.execution_id)
                call.status, call.result = "failed", {"error": "execution_interrupted", "message": "执行中断，未自动重放"}
                session.commit()
                return call.result
        if name == "read":
            if args.get("ref"):
                value = materials.read_reference(session, context, execution, args["ref"], args["offset"], args["limit"])
                receipts = evidence.source_receipts(session, [args["ref"]], context.workspace_id)
            else:
                receipts = materials.file_receipts(session, context.workspace_id, args["path"])
                value = fs.read(args["path"], args["offset"], args["limit"])
            value = {**value, "provenance_ids": sorted(receipts)}
            call = WorkspaceToolCall(id=new_uuid(), workspace_id=context.workspace_id, scope=context.scope,
                call_key=key, tool=name, args_hash=signature, status="succeeded", execution_id=None,
                state=_state(session, context, execution, receipts, key), result=value, created_at=now())
            session.add(call)
            session.commit()
            return value
        if name == "bash" and execution and execution[0].orchestration.get("constraints", {}).get("no_code"):
            raise DomainError("permission_denied", "本次研究明确禁止执行代码")
        receipts = materials.source_refs(session, context, execution)
        receipts.update(materials.file_receipts(session, context.workspace_id))
        receipts.update(ref for row in session.scalars(select(WorkspaceToolCall).where(
            WorkspaceToolCall.workspace_id == context.workspace_id, WorkspaceToolCall.scope == context.scope,
            WorkspaceToolCall.status == "succeeded")) for ref in row.state.get("receipts", []))
        evidence.require_receipts(session, receipts)
        if call is None:
            fs.recover()
            before = fs.snapshot()
            before_archive = pack(before)
            call = WorkspaceToolCall(id=new_uuid(), workspace_id=context.workspace_id, scope=context.scope,
                call_key=key, tool=name, args_hash=signature, status="running",
                execution_id=new_uuid() if name == "bash" else None,
                state=_state(session, context, execution, receipts, key), result=None, created_at=now())
            if name == "bash":
                call.state = {**call.state, "program": args, "input_fingerprint": "sha256:" + sha(before_archive)}
            folder = private / "calls" / call.id.hex
            atomic_write(folder / "before.tar", before_archive)
            session.add(call)
            attempt["id"] = call.id
            session.commit()
        else:
            folder = private / "calls" / call.id.hex
            before = unpack((folder / "before.tar").read_bytes())
        call_id, execution_id, status = call.id, call.execution_id, call.status
        frozen = {}
        if name == "bash":
            frozen = materials.materialize_references(session, context, execution, args.get("input_refs", []))
            receipts.update(evidence.source_receipts(session, list(frozen), context.workspace_id))
            call.state = {**call.state, "receipts": sorted(receipts)}
            session.commit()

    if status != "prepared":
        try:
            if name == "bash":
                result, after = bash_runtime().run(execution_id, BashProgram.model_validate(args), before,
                                                check=lambda: _check(context), materials=frozen)
            else:
                # Validate all edits on a private copy before publishing anything.
                with tempfile.TemporaryDirectory() as directory:
                    stage = ProjectFiles(directory)
                    for path, raw in before.items():
                        atomic_write(stage.path(path), raw)
                    if name == "write":
                        result = stage.write(args["path"], args["content"], args.get("expected_sha256"))
                    else:
                        result = stage.edit(args["path"], args["replacements"], args["expected_sha256"])
                    after = stage.snapshot()
            _check(context)
            atomic_write(folder / "after.tar", pack(after))
            with session_factory()() as session:
                context.guard(session)
                evidence.require_receipts(session, receipts)
                call = session.get(WorkspaceToolCall, call_id)
                if name == "bash":
                    call.state = {**call.state, "input_fingerprint": result["input_fingerprint"]}
                call.status, call.result = "prepared", result
                session.commit()
        except BaseException as exc:
            if execution_id:
                bash_runtime().reconcile(execution_id)
            with session_factory()() as session:
                call = session.get(WorkspaceToolCall, call_id)
                call.status = "failed"
                call.result = {"error": getattr(exc, "code", "core_tool_failed"),
                               "message": getattr(exc, "message", "核心工具执行失败，未回写文件")}
                session.commit()
            raise
    else:
        after = unpack((folder / "after.tar").read_bytes())
    with session_factory()() as session:
        fs, _, execution = materials.project(session, context)
        evidence.require_receipts(session, receipts)
        call = session.get(WorkspaceToolCall, call_id)
        changes = fs.publish(before, after, str(call_id))
        artifacts, file_ids = materials.publish_files(session, context, execution, after, changes, receipts)
        result = {**call.result, "changes": changes, "artifact_refs": artifacts, "file_ids": file_ids,
                  "provenance_ids": sorted(receipts)}
        if name == "bash" and result.get("exit_code") == 0 and not result.get("timed_out") and (
                result.get("stdout", "").strip() or changes):
            result.update(calculation_ref="calc_" + str(call.id),
                          input_fingerprint=call.state["input_fingerprint"],
                          result_hash="sha256:" + sha(json.dumps(result, sort_keys=True).encode()))
            if execution:
                program = call.state["program"]
                metadata = {"language": "bash", "parameters": {}, "assumptions": [],
                    "input_refs": program.get("input_refs", []), "provenance_ids": sorted(receipts),
                    "input_fingerprint": call.state["input_fingerprint"], "environment": result["image_id"],
                    "code_ref": {"core_call_id": str(call.id), "content_hash": "sha256:" + sha(program["command"].encode()),
                                 "command": program["command"]}, "output_refs": artifacts}
                call.state = {**call.state, "calculation": metadata}
        call.status, call.result = "succeeded", result
        session.commit()
    if execution_id:
        # Publication is committed before cleanup. A retry reads the result.
        sandbox_client().release(execution_id)
    return result
