from dataclasses import replace

import pytest

from finance_multiagent.application.workspaces import tools as core_tools
from finance_multiagent.harness.factory import build_engine
from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.harness.tools.catalog import ToolCatalog
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.tools.workspace import tool_specs


class Backend:
    def execute(self, name, arguments):
        return {"tool": name, "arguments": arguments}


def test_adapters_preserve_all_trusted_policies_and_fingerprints(monkeypatch):
    definitions = [replace(spec, version="2", idempotent=True, read_only=True, risk="high",
                           caller_modes=frozenset({"direct", "ptc"})) for spec in tool_specs(Backend())]
    from finance_multiagent.harness.tools import workspace
    monkeypatch.setattr(workspace, "tool_specs", lambda backend: definitions)
    engine = build_engine(model=None, tools=core_tools._adapt(Backend()), gateway=None, checkpoints=None, prompt="")
    registered = engine.dispatcher.registry.entries()
    for spec in definitions:
        assert registered[spec.name].fingerprint == spec.fingerprint
        assert registered[spec.name].handler({}, None) == {"tool": spec.name, "arguments": {}}

    import asyncio
    from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    permission = PermissionManager(lambda *args: "allow")
    context = RuntimeContext(RunContext("w", "u", "r", "n", "main",
                             allowed_tools=frozenset({"write"}), caller_mode="ptc"))
    assert asyncio.run(permission.decide(context, registered["write"], {})) == "ask"
    denied = replace(context, run=replace(context.run, denied_tools=frozenset({"write"})))
    assert asyncio.run(permission.decide(denied, registered["write"], {})) == "deny"


def test_policy_change_invalidates_loaded_tool_without_schema_change():
    original = replace(tool_specs(Backend())[0], name="custom_read")
    def adapt(spec):
        return ToolCall(spec.name, spec.description, spec.schema, lambda args: args, trusted_spec=spec)
    tools = [adapt(original)]
    catalog = ToolCatalog(lambda: tools)
    loaded = catalog.load("custom_read")
    state = {"loaded_tools": {loaded["name"]: loaded["fingerprint"]}}
    assert catalog.resolve("custom_read", state).trusted_spec == original
    tools[0] = adapt(replace(original, risk="high"))
    with pytest.raises(DomainError):
        catalog.resolve("custom_read", state)


def test_registering_new_tool_does_not_expand_visibility_or_role_grant():
    from finance_multiagent.application.research.roles import active
    from finance_multiagent.application.research.roles import narrow
    tool = ToolCall("new_tool", "new", {"type": "object"}, lambda args: args)
    assert ToolCatalog(lambda: [tool]).visible({}) == []
    with pytest.raises(DomainError):
        narrow(active("financial_analyst"), {"tools": ["new_tool"]})
