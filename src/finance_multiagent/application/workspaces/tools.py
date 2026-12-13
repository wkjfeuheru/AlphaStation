"""Compatibility assembly for resident tools; implementation is injected through a backend."""
from finance_multiagent.harness.tools.workspace import Read
from finance_multiagent.harness.tools.workspace import Write
from finance_multiagent.harness.tools.workspace import Replacement
from finance_multiagent.harness.tools.workspace import Edit
from finance_multiagent.harness.tools.workspace import SPECS
from finance_multiagent.harness.tools.workspace import tool_specs
from finance_multiagent.application.workspaces.execution import CoreContext
from finance_multiagent.application.workspaces.execution import WorkspaceToolService
from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall


from finance_multiagent.harness.tools.adapter import adapt_workspace as _adapt


def tools_for(context):
    return _adapt(WorkspaceToolService(context))


def for_owner(owner, *, stop=lambda: False):
    from finance_multiagent.application.workspaces.execution import for_owner as service_for_owner
    return _adapt(service_for_owner(owner, stop=stop))


def for_turn(turn, token, *, stop):
    from finance_multiagent.application.workspaces.execution import for_turn as service_for_turn
    return _adapt(service_for_turn(turn, token, stop=stop))
