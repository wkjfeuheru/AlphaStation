"""One dispatcher for model-originated and sandbox-originated tool calls."""
from finance_multiagent.harness.core.contracts import ToolResult
from .registry import model_name


class ToolDispatcher:
    def __init__(self, registry, gateway):
        self.registry, self.gateway = registry, gateway

    async def describe(self, state, context):
        run = context.run
        return [spec.definition() for spec in self.registry.entries().values()
                if {spec.name, model_name(spec.name)}.intersection(run.allowed_tools)
                and not {spec.name, model_name(spec.name)}.intersection(run.denied_tools)
                and run.caller_mode in spec.caller_modes]

    async def execute(self, call, context):
        try:
            spec = self.registry.resolve(call.name)
        except LookupError:
            return ToolResult(status="error", error="TOOL_UNAVAILABLE")
        # The registered handler is the Direct or PTC executor entry. Neither
        # path obtains a backend handle without crossing the same gateway.
        return await self.gateway.invoke(spec, call, context)
