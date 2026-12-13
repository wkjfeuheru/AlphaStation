"""Translate tool handler returns and domain errors using the existing result contract."""
import asyncio
import inspect
import json
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.core.contracts import ToolResult


async def invoke_handler(spec, call, context):
    if inspect.iscoroutinefunction(spec.handler):
        return await spec.handler(call.arguments, context)
    value = await asyncio.to_thread(spec.handler, call.arguments, context)
    return await value if inspect.isawaitable(value) else value


class InvocationExecutor:
    async def _execute(self, spec, call, context):
        try:
            value = await invoke_handler(spec, call, context)
            if isinstance(value, ToolResult):
                return value
            parsed = value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except (TypeError, ValueError):
                    parsed = value
            if isinstance(parsed, dict) and parsed.get("error"):
                code = parsed["error"]
                return ToolResult(status="unknown_outcome" if code in {"unknown_call", "unknown_outcome"} else "error",
                                  error=code, content=parsed)
            return ToolResult(content=value)
        except DomainError as error:
            if error.code in {"workspace_recovery_required", "stale_execution", "budget_exceeded",
                              "execution_paused", "cancelled"}:
                raise
            return ToolResult(status="unknown_outcome" if error.code in {"unknown_call", "unknown_outcome"}
                              else "error", error=error.code, content={"message": error.message})

