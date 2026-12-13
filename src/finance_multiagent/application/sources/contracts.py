"""Locally reviewed execution policies; remote annotations never grant authority."""
import os

from finance_multiagent.harness.tools.adapter import CallableTool
from finance_multiagent.harness.tools.registry import ToolSpec
from .iwencai import TOOLS
from .surface import classify_tool


def approved_tools():
    declared = {'iwencai::' + name for name, entry in TOOLS.items()
                if entry.get('read_only') is True and 'ptc' in entry.get('caller_modes', [])}
    # Deprecated deployment lists can only narrow the reviewed declarations.
    configured = {item.strip() for item in os.getenv('FMA_S4_READ_TOOLS', '').split(',') if item.strip()}
    return declared & configured if configured else declared


def source_spec(name, description, schema, invoke, *, view=None, receipt_policy='gateway'):
    server, _, original = name.partition('::')
    declaration = view or classify_tool(server, original)
    if view is not None and declaration.qualified_name != name:
        raise ValueError("source declaration does not match the registered tool")
    allow_ptc = declaration.read_only and "ptc" in declaration.caller_modes and name in approved_tools()
    modes = frozenset({"direct", "ptc"}) if allow_ptc else frozenset({"direct"})
    return ToolSpec(name, description, schema, lambda args, context: invoke(args),
                    read_only=declaration.read_only, caller_modes=modes,
                    resource_policy='application', receipt_policy=receipt_policy)


def source_tool(name, description, schema, invoke, *, view=None, receipt_policy='gateway', ptc_enabled=True):
    from dataclasses import replace
    spec = source_spec(name, description, schema, invoke, view=view, receipt_policy=receipt_policy)
    if not ptc_enabled:
        spec = replace(spec, caller_modes=frozenset({'direct'}))
    return CallableTool(name, description, schema, invoke, trusted_spec=spec)
