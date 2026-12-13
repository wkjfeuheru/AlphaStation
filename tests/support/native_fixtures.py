"""Scripted model and CAS checkpoint fixtures; never imported by production."""
from copy import deepcopy
import json

from finance_multiagent.harness.core.contracts import ModelResponse
from finance_multiagent.harness.core.messages import from_wire
from finance_multiagent.harness.core.messages import to_wire


class ScriptedModel:
    def __init__(self, *, responses):
        self.responses = iter(responses)
        self.requests = []
        self.seen = []

    def request_size(self, request):
        return len(json.dumps([request.messages, request.tools]).encode()) + 256

    async def complete(self, request, context):
        self.requests.append(request)
        self.seen.append({tool["name"] for tool in request.tools})
        message = next(self.responses)
        if isinstance(message, ModelResponse):
            return message
        if isinstance(message, str):
            return ModelResponse(content=message)
        wire = to_wire(message)
        return ModelResponse(content=wire["content"], tool_calls=wire.get("tool_calls", []),
                             usage=message.usage_metadata)


class MemoryCheckpoints:
    def __init__(self):
        self.rows = {}

    async def load(self, namespace):
        return deepcopy(self.rows.get(namespace))

    async def commit(self, namespace, state, expected_revision):
        if self.rows.get(namespace, {}).get("revision", 0) != expected_revision:
            raise ValueError("checkpoint revision conflict")
        value = json.loads(json.dumps(state, allow_nan=False))
        value["revision"] = expected_revision + 1
        self.rows[namespace] = value
        return value["revision"]

    def get(self, config):
        state = self.rows.get(config["configurable"]["thread_id"])
        return {"channel_values": {"messages": [from_wire(m) for m in state["messages"]]}} if state else None
