from types import SimpleNamespace

from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext


def context(depth=0):
    return RuntimeContext(RunContext("w", "u", "run", "ns", "subagent" if depth else "main", depth=depth))


def test_delegation_middleware_checks_depth_before_entering_service():
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentMiddleware
    calls = []
    service = SimpleNamespace(dispatch=lambda args, ctx: calls.append(args) or {"task_id": "t"},
                              wait=lambda args, ctx: {"status": "ready"})
    capability = SubagentMiddleware(service, dispatch_schema={"type": "object"}, wait_schema={"type": "object"})
    result = capability.tools[0].handler({}, context(1))
    assert result.error == "PERMISSION_DENIED" and calls == []
    assert capability.tools[0].handler({}, context()).content == {"task_id": "t"}


def test_wait_tool_returns_durable_wait_reference_and_can_resume():
    from finance_multiagent.harness.capabilities.subagent.middleware import SubagentMiddleware
    state = {"status": "waiting", "tasks": {"t": "RUNNING"}}
    service = SimpleNamespace(dispatch=lambda args, ctx: {}, wait=lambda args, ctx: dict(state))
    capability = SubagentMiddleware(service, dispatch_schema={}, wait_schema={})
    wait = capability.tools[1]
    result = wait.handler({"task_ids": ["t"]}, context())
    assert result.status == "waiting" and result.wait_ref
    state["status"] = "ready"
    assert wait.handler({"task_ids": ["t"]}, context()).status == "ok"


def test_local_planning_changes_only_capability_state():
    from finance_multiagent.harness.capabilities.planning.middleware import LocalPlanningMiddleware
    capability = LocalPlanningMiddleware()
    result = capability.tools[0].handler({"items": [{"id": "one", "text": "inspect", "status": "pending"}]}, context(1))
    assert set(result.state_delta) == {"planning"}
    assert result.state_delta["planning"]["items"][0]["text"] == "inspect"
