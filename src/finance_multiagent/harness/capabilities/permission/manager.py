import inspect

from ...tools.registry import model_name


class PermissionManager:
    def __init__(self, resource_decision=None):
        self.resource_decision = resource_decision

    async def decide(self, context, tool, arguments):
        run = context.run
        aliases = {tool.name, model_name(tool.name)}
        if (not aliases.intersection(run.allowed_tools) or aliases.intersection(run.denied_tools)
                or run.caller_mode not in tool.caller_modes):
            return "deny"
        if run.caller_mode == "ptc" and (tool.executor_kind == "ptc" or tool.name in {
                "task", "task_wait", "agent_dispatch", "agent_wait"}):
            return "deny"
        if tool.resource_policy and self.resource_decision is None:
            return "deny"
        if self.resource_decision is not None:
            value = self.resource_decision(context, tool, arguments)
            decision = await value if inspect.isawaitable(value) else value
            if decision not in {"allow", "ask", "deny"}:
                raise ValueError("permission provider returned an invalid decision")
            if decision != "allow":
                return decision
        return "ask" if tool.risk == "high" else "allow"
