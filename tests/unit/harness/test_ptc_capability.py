
import pytest

from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware, ExecuteCode
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext


def test_execute_code_is_a_registered_meta_tool_and_delegates_validated_program():
    seen = []
    class Runtime:
        def execute(self, program, context):
            seen.append((program, context))
            return {"summary": "calculated"}
    middleware = PTCMiddleware(Runtime())
    tool, = middleware.tools
    context = RuntimeContext(RunContext(workspace_id="w", user_id="u", run_id="r", namespace="n",
                                        role="main", allowed_tools=frozenset({"execute_code"})))
    result = tool.handler({"code": "return {summary: 'calculated'};"}, context)
    assert tool.name == "execute_code" and tool.executor_kind == "ptc"
    assert result == {"summary": "calculated"}
    assert seen[0][0].tools == []
    assert seen[0][1] is context


def test_recursive_program_tools_are_rejected_before_runtime():
    for name in ("task", "task_wait", "execute_code", "agent_dispatch"):
        with pytest.raises(ValueError):
            ExecuteCode(code="return {};", tools=[name])
