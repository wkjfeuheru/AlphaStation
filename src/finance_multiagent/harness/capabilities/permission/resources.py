"""Legacy resource adapters enforce the same host approval boundary."""
from fnmatch import fnmatchcase
from .current import authorized_call
from finance_multiagent.shared.errors import require


def require_approval_gate(patterns, tool):
    if any(fnmatchcase(tool, pattern) for pattern in patterns):
        permit = authorized_call.get()
        from finance_multiagent.harness.runtime.invocations import tool_call_id
        require(permit == (tool, tool_call_id.get()), "approval_required", "此调用须通过工具审批入口")
