"""Bind the program capability to the existing fenced sandbox execution service."""

from finance_multiagent.shared.errors import DomainError, require
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.harness.ports.sandbox import Program
from finance_multiagent.application.research import programs as execution
from finance_multiagent.infrastructure.persistence import tool_receipts


from finance_multiagent.harness.capabilities.ptc.runtime import PreparedProgram

class ProgramTransactions:
    def __init__(self, owner, registry):
        self.owner, self.registry = dict(owner), registry

    def prepare(self, request, context, logical, payload):
        from finance_multiagent.application.compat.profiles import profile_for_plan
        from finance_multiagent.application.research.agent_tools import live_tools
        from finance_multiagent.application.research.agent_tools import task_scope
        with session_factory()() as session:
            plan, task, run, _ = execution.scope(session, self.owner)
            profile = profile_for_plan(plan)
            if not payload["tools"]:
                from finance_multiagent.application.workspaces.tools import SPECS
                from finance_multiagent.harness.tools.registry import model_name
                candidates = {name for name in SPECS.keys() | execution.approved_tools()
                              if {name, model_name(name)} & set(context.run.allowed_tools)}
                require(len(candidates) <= 32, "invalid_argument", "请明确指定本次程序需要的工具")
                payload["tools"] = sorted(candidates)
            program = Program.model_validate(payload)
            if "task_id" in self.owner:
                _, _, _, instance, _, _ = task_scope(session, self.owner)
                current = live_tools(session, plan, instance)
                require(profile.child_ptc and "execute_code" in current, "permission_denied", "子任务无程序执行授权")
                require(set(program.tools) <= current.keys(), "permission_denied", "程序工具超出子任务授权")
            else:
                require(profile.ptc, "permission_denied", "主 Agent 未开启程序执行能力")
            execution.grants(session, plan, program, execution.broker().images())
            # A completed receipt remains replayable after capacity is reduced.
            if tool_receipts.latest(session, plan.id, logical) is None:
                execution.store.check_capacity(program.slots)
            call, fresh = tool_receipts.begin(session, plan, run, logical, "execute_code", request.model_dump(mode="json"))
            if not fresh and call.status == "succeeded":
                from finance_multiagent.application.provenance.evidence import require_receipts
                from finance_multiagent.application.provenance.evidence import run_content
                require_receipts(session, call.provenance_ids)
                require(run_content(session, run, call.result) == call.result,
                        "source_authorization_required", "程序结果来源已撤权")
                return PreparedProgram(program, call.id, True, call.result)
            if not fresh and call.status == "failed" and call.error == "sandbox_capacity":
                raise DomainError("sandbox_capacity", "该次程序未获得沙箱容量，未执行")
            require(call.status == "running", "unknown_call", "程序调用结果需核对，不能整段重放")
            prior = execution.store.prior(session, task, logical)
            if not fresh and prior:
                require(prior.status in {"queued", "reserved", "running", "export_pending", "succeeded"},
                        "unknown_call", "中断的程序不能自动从头重放")
                if prior.status in {"reserved", "running"} and (prior.task_run_id or prior.plan_run_id) != run.id:
                    observed = execution.broker().inspect(prior.id)
                    require(observed and observed["status"] == "exited" and not observed.get("error"),
                            "unknown_call", "旧程序未确认完成，需要核对")
                    execution.store.change(session, prior, "export_pending")
            ident = call.id
            session.commit()
        return PreparedProgram(program, ident)

    def reserve(self, program, logical):
        with session_factory()() as session:
            plan, task, run, _ = execution.scope(session, self.owner)
            prior = execution.store.prior(session, task, logical)
            unstarted = prior is None or (prior.status == "queued" and prior.started_at is None)
            try:
                row, frozen = execution.next_ticket(session, plan, task, program, {}, language="javascript",
                    logical=logical, run=run, refs=program.input_refs)
            except DomainError as exc:
                if not unstarted or exc.code != "sandbox_capacity":
                    raise
                row = execution.store.prior(session, task, logical)
                if row is not None and (row.status != "queued" or row.started_at is not None):
                    raise
                self._fail_unstarted(session, plan, run, logical, row)
                raise
            if unstarted and row.status == "failed" and row.error == "sandbox_capacity" and row.started_at is None:
                self._fail_unstarted(session, plan, run, logical, row)
            else:
                session.commit()
            return row.status, row.id, frozen

    @staticmethod
    def _fail_unstarted(session, plan, run, logical, row):
        # scope() holds the plan lease. Never resolve a previous owner's receipt.
        call = tool_receipts.latest(session, plan.id, logical)
        if (call is None or call.tool != "execute_code" or call.status != "running"
                or (call.task_run_id or call.plan_run_id) != run.id):
            raise DomainError("unknown_call", "调用归属或状态已变化，需要核对")
        if row is not None:
            require((row.task_run_id or row.plan_run_id) == run.id and row.started_at is None
                    and row.status in {"queued", "failed"}, "unknown_call", "沙箱票据归属或状态已变化")
            execution.store.change(session, row, "failed", "sandbox_capacity")
        tool_receipts.finish(session, call, "failed", error="sandbox_capacity")
        session.commit()

    def run(self, row_id, program, frozen):
        return execution.execute(self.owner, row_id, program, {}, frozen, self.registry)

    def complete(self, ident, row_id, result):
        with session_factory()() as session:
            execution.scope(session, self.owner, row_id, settle=True)
            from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
            call = session.get(ToolInvocation, ident)
            tool_receipts.finish(session, call, "succeeded", result=result,
                                 provenance_ids=result.get("provenance_ids", []))
            session.commit()
