import json

import pytest

from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.application.runtime import run_agent
from finance_multiagent.application.runtime import main_profile
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.core.messages import AIMessage
from support.native_fixtures import ScriptedModel, MemoryCheckpoints


def test_task_wait_releases_engine_and_resumes_same_pending_call():
    status = {"value": "waiting"}
    tools = [ToolCall("agent_dispatch", "delegate", {"type": "object"}, lambda args: "{}"),
             ToolCall("agent_wait", "wait", {"type": "object"},
                      lambda args: json.dumps({"status": status["value"], "tasks": {"t": "RUNNING"}}))]
    model = ScriptedModel(responses=[AIMessage(tool_calls=[{"id": "w", "name": "task_wait", "args": {}}]),
                                    AIMessage(content="children ready")])
    store = MemoryCheckpoints()
    kwargs = dict(mode="task", profile=main_profile(), tools=tools, checkpoint_thread="wait-main", user_text="delegate",
                  on_token=lambda *_: None, should_stop=lambda: False, model=model, saver=store, resume_checkpoint=True)
    with pytest.raises(DomainError) as caught:
        run_agent(**kwargs)
    assert caught.value.code == "agent_waiting"
    assert store.rows["wait-main"]["phase"] == "waiting" and len(model.requests) == 1
    status["value"] = "ready"
    assert run_agent(**kwargs)[0] == "children ready"
    assert len(model.requests) == 2
    assert model.requests[-1].messages[-1]["tool_call_id"] == "w"
