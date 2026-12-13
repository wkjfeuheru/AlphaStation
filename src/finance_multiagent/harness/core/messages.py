"""Message values for history, context and the application compatibility boundary.

The engine persists ordinary dictionaries, never framework message objects.
"""
from pydantic import BaseModel, Field


class Message(BaseModel):
    type: str
    content: str | list = ""
    name: str | None = None
    id: str | None = None
    tool_calls: list[dict] = Field(default_factory=list)
    tool_call_id: str | None = None
    usage_metadata: dict | None = None
    status: str = "success"

    def __init__(self, content="", **data):
        super().__init__(content=content, **data)


class HumanMessage(Message):
    type: str = "human"


class AIMessage(Message):
    type: str = "ai"


class SystemMessage(Message):
    type: str = "system"


class ToolMessage(Message):
    type: str = "tool"


def to_wire(message):
    if isinstance(message, dict):
        if "role" in message:
            return dict(message)
        message = Message.model_validate(message)
    if isinstance(message, (tuple, list)):
        message = Message(type=message[0], content=message[1])
    role = {"human": "user", "ai": "assistant"}.get(message.type, message.type)
    result = {"role": role, "content": message.content}
    if message.id:
        result["id"] = message.id
    if message.name:
        result["name"] = message.name
    if message.tool_calls:
        result["tool_calls"] = [{"id": c["id"], "name": c["name"],
                                  "arguments": c.get("arguments", c.get("args", {}))}
                                 for c in message.tool_calls]
    if message.tool_call_id:
        result["tool_call_id"] = message.tool_call_id
    return result


def from_wire(value):
    if isinstance(value, Message):
        return value
    if "role" not in value:
        return Message.model_validate(value)
    data = dict(value)
    role = data.pop("role")
    data["type"] = {"user": "human", "assistant": "ai"}.get(role, role)
    return Message.model_validate(data)


def messages_to_dict(messages):
    return [to_wire(message) for message in messages]
