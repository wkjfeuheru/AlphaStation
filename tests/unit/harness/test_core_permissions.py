import json
from types import SimpleNamespace


def test_captured_core_tool_rechecks_live_deny_at_resource_boundary(monkeypatch):
    from finance_multiagent.application.workspaces import tools as core_tools
    from finance_multiagent.application.workspaces import tool_execution
    plan = SimpleNamespace(root_spec={"tool_grant": {"deny": []}})
    context = core_tools.CoreContext("w", "plan:p:v1", lambda session: (plan, None, None), owner={"plan_id": "p"})
    writes = []
    def execute(bound, name, args):
        bound.guard(None)
        writes.append(args)
        return {"ok": True}
    monkeypatch.setattr(tool_execution, "execute", execute)
    tool = next(t for t in core_tools.tools_for(context) if t.name == "write")
    plan.root_spec["tool_grant"]["deny"] = ["write"]
    result = json.loads(tool.invoke({"path": "x", "content": "blocked"}))
    assert result["error"] == "permission_denied"
    assert writes == []
