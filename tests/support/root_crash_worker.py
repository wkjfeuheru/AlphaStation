"""Process-kill recovery through the actual native loop and PostgreSQL receipts."""
import asyncio
import os
import sys
from uuid import UUID

from finance_multiagent.application.runtime import checkpointer
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.research import root_state as root
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.contracts import ModelResponse
from finance_multiagent.harness.core.engine import AgentEngine
from finance_multiagent.harness.tools.registry import ToolRegistry, ToolSpec
from finance_multiagent.harness.tools.dispatcher import ToolDispatcher
from finance_multiagent.harness.tools.gateway import ToolGateway
from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
from finance_multiagent.application.research.invocations import ExistingInvocationService
from finance_multiagent.composition.agents import initialize

assert os.getenv("FMA_S1_TEST") == "1" and os.environ["POSTGRES_DB"].endswith("_s1_test")
initialize()
plan_id, crash = UUID(sys.argv[1]), sys.argv[2] == "crash"
with session_factory()() as session:
    owner = root.claim(session, plan_id)
    assert owner
    session.commit()


def calculate(args, context):
    assert crash, "Completed tool was replayed after process restart"
    with session_factory()() as session:
        call = root.begin_call(session, owner, "fixture-calculate", "fixture", {})
        root.complete_call(session, owner, call.id, {"return": 42}, provenance_ids=[])
        session.commit()
    return 42


class Model:
    async def complete(self, request, context):
        if any(m["role"] == "tool" for m in request.messages):
            if crash:
                os._exit(73)
            return ModelResponse(content="43")
        return ModelResponse(tool_calls=[{"id": "calculate", "name": "fixture", "arguments": {}}])


namespace = f"plan:{plan_id}:v1"
context = RuntimeContext(RunContext("fixture", "fixture", str(plan_id), namespace, "main",
                                    allowed_tools=frozenset({"fixture"})))
gateway = ToolGateway(permission=PermissionManager(), emit=lambda event: None,
                      invocations=ExistingInvocationService())
engine = AgentEngine(model=Model(), dispatcher=ToolDispatcher(ToolRegistry([
    ToolSpec("fixture", "calculate", {"type": "object"}, calculate)]), gateway), checkpoints=checkpointer())
result = asyncio.run(engine.run(context, messages=[{"role": "user", "content": "calculate"}] if crash else (),
                                resume=not crash))
assert result.status == "completed" and result.answer == "43"
with session_factory()() as session:
    root.finish(session, owner, {"value": 43}, checkpoint=result.checkpoint_ref)
    session.commit()
