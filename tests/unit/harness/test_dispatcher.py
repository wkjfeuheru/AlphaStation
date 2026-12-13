import asyncio
from importlib.util import find_spec

from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.core.contracts import ToolResult
from finance_multiagent.harness.tools.registry import ToolRegistry, ToolSpec


def dispatcher_type():
    assert find_spec("finance_multiagent.harness.tools.dispatcher"), "tool dispatcher is missing"
    from finance_multiagent.harness.tools.dispatcher import ToolDispatcher
    return ToolDispatcher


class Gateway:
    async def invoke(self, spec, call, context):
        return ToolResult(content=await spec.handler(call.arguments, context))


def test_same_dispatcher_routes_direct_and_execute_code_to_registered_handlers():
    Dispatcher = dispatcher_type()

    async def direct(args, context):
        return {"path": "direct", "value": args["x"]}

    async def ptc(args, context):
        return {"path": "ptc", "program": args["code"]}

    registry = ToolRegistry([
        ToolSpec("read", "read", {"type": "object"}, direct),
        ToolSpec("execute_code", "program", {"type": "object"}, ptc, executor_kind="ptc"),
    ])
    context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main", allowed_tools=frozenset({"read", "execute_code"})))
    dispatcher = Dispatcher(registry, Gateway())
    normal = asyncio.run(dispatcher.execute(ToolCall(id="a", name="read", arguments={"x": 1}), context))
    program = asyncio.run(dispatcher.execute(ToolCall(id="b", name="execute_code", arguments={"code": "program"}), context))
    assert normal.content == {"path": "direct", "value": 1}
    assert program.content == {"path": "ptc", "program": "program"}


def test_removed_tool_is_not_resolved_from_a_stale_catalog():
    Dispatcher = dispatcher_type()
    tools = [ToolSpec("read", "read", {}, lambda args, context: None)]
    dispatcher = Dispatcher(ToolRegistry(lambda: tools), Gateway())
    context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main", allowed_tools=frozenset({"read"})))
    assert len(asyncio.run(dispatcher.describe({}, context))) == 1
    tools.clear()
    result = asyncio.run(dispatcher.execute(ToolCall(id="a", name="read"), context))
    assert result.status == "error" and result.error == "TOOL_UNAVAILABLE"
