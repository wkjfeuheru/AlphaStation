"""Program invocation identity, queueing, cancellation and receipt completion."""
from dataclasses import dataclass
from time import sleep
import re
from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.harness.ports.sandbox import Program
from finance_multiagent.shared.errors import DomainError, require
from finance_multiagent.shared.serialization import digest

@dataclass(frozen=True)
class PreparedProgram:
    program: Program
    invocation_id: object
    cached: bool = False
    result: object = None

def program_identity(namespace, call_id):
    return "program:" + digest([namespace, call_id])[7:]


class ProgramRuntime:
    def __init__(self, transactions):
        self.transactions = transactions

    def execute(self, request, context):
        logical = tool_call_id.get()
        require(logical, "contract_violation", "程序调用缺少宿主身份")
        logical = program_identity(context.run.namespace, logical)
        payload = request.model_dump(mode="json")
        if not re.search(r"\bexport\s+default\b", request.code):
            payload["code"] = "export default async function({tools, input, materials, output, research}) {\n" + request.code + "\n}"
        prepared = self.transactions.prepare(request, context, logical, payload)
        if prepared.cached:
            return prepared.result
        while True:
            if context.cancelled():
                raise DomainError("cancelled", "程序已取消")
            status, row_id, frozen = self.transactions.reserve(prepared.program, logical)
            require(status != "failed", "sandbox_capacity", "等待沙箱资源超时")
            if status != "queued":
                break
            sleep(.25)
        result = self.transactions.run(row_id, prepared.program, frozen)
        self.transactions.complete(prepared.invocation_id, row_id, result)
        return result
