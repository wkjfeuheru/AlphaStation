import asyncio
import os

import pytest
from finance_multiagent.harness.capabilities.context.outputs import OutputMiddleware
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.core.contracts import ToolResult

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated stores required")


def test_large_tool_output_is_offloaded_once_and_remains_readable(factory, planned):
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.delivery.artifacts import ResearchArtifacts
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.shared.ids import decode_id
    store = object_store()
    if not store.bucket_exists(bucket_name()):
        store.make_bucket(bucket_name())
    with factory() as session:
        plan = root_execution.locked(session, planned)
        owner = root_execution.claim(session, planned)
        context = RuntimeContext(RunContext(str(plan.workspace_id), plan.root_spec["initiator_id"],
                                            str(owner["run_id"]), "artifact-test", "main"))
        session.commit()
    middleware = OutputMiddleware(ResearchArtifacts(owner))
    value = {"rows": list(range(20000))}
    call = ToolCall(id="c", name="financial_query", arguments={}, logical_id="large-output")
    async def exercise():
        await middleware.before_agent({}, context)
        async def tool(_):
            return ToolResult(content=value)
        first = await middleware.wrap_tool_call(call, tool)
        assert "rows" not in first.content
        second = await middleware.wrap_tool_call(call, tool)
        assert second.content == first.content
        return first.content["artifact_ref"]
    reference = asyncio.run(exercise())
    with factory() as session:
        row = session.get(Artifact, decode_id("art", reference["artifact_id"]))
        import json
        assert json.loads(read_artifact(row)) == value
