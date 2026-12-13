import asyncio
from dataclasses import replace
from types import SimpleNamespace

from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.tools.registry import ToolSpec
from finance_multiagent.harness.capabilities.hitl.service import ApprovalService


def test_pending_approval_never_allows_execution_and_rejection_is_explicit():
    class Repository:
        decision = "pending"
        def request(self, context, spec, call, key, signature):
            return SimpleNamespace(id="approval", status=self.decision)
    repository = Repository()
    service = ApprovalService(repository)
    context = RuntimeContext(RunContext("w", "u", "r", "n", "main", allowed_tools={"write"}))
    spec = ToolSpec("write", "write", {"type": "object"}, None, risk="high")
    call = ToolCall(id="c", name="write", arguments={"path": "one"}, logical_id="call")
    pending = asyncio.run(service.authorize(context, spec, call))
    assert pending.status == "waiting" and pending.wait_ref == "tool-approval:approval"
    repository.decision = "rejected"
    assert asyncio.run(service.authorize(context, spec, call)).error == "APPROVAL_REJECTED"
    repository.decision = "approved"
    assert asyncio.run(service.authorize(context, spec, call)) is None
    child = replace(context, run=replace(context.run, caller_mode="ptc"))
    assert asyncio.run(service.authorize(child, spec, call)).error == "APPROVAL_REQUIRES_DIRECT"
