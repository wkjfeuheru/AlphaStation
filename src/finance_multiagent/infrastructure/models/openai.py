"""Native OpenAI-compatible tool calling; only complete calls leave the adapter."""
import asyncio
from copy import deepcopy
import inspect
import json

from jsonschema import Draft202012Validator

from finance_multiagent.harness.core.completion import decode_result
from finance_multiagent.harness.core.contracts import ModelResponse
from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.ports.models import StructuredOutputError

RESULT_TOOL = "__harness_result"


def payload(request, model):
    messages = deepcopy(request.messages)
    if request.system_prompt:
        messages.insert(0, {"role": "system", "content": request.system_prompt})
    for message in messages:
        message.pop("id", None)  # Host input deduplication metadata is not a provider field.
        if message.get("tool_calls"):
            message["tool_calls"] = [{"id": call["id"], "type": "function", "function": {
                "name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False, allow_nan=False)
            }} for call in message["tool_calls"]]
    definitions = deepcopy(request.tools)
    if any(tool["name"] == RESULT_TOOL for tool in definitions):
        raise ValueError("reserved structured output tool name")
    if request.response_schema is not None:
        definitions.append({"name": RESULT_TOOL, "description": "Return the validated final result.",
                            "parameters": request.response_schema})
    result = {"model": model, "messages": messages, "max_tokens": request.max_output_tokens,
              "temperature": 0, "stream": True, "stream_options": {"include_usage": True}}
    if definitions:
        result["tools"] = [{"type": "function", "function": definition} for definition in definitions]
    if request.response_schema is not None and not request.tools:
        result["tool_choice"] = {"type": "function", "function": {"name": RESULT_TOOL}}
    return result


class OpenAIBackend:
    def __init__(self, client, *, model):
        if client.max_retries != 0:
            raise ValueError("SDK retries must be disabled; the Harness owns attempts")
        self.client, self.model = client, model

    def request_size(self, request):
        return len(json.dumps(payload(request, self.model), ensure_ascii=False, allow_nan=False).encode()) + 256

    async def complete(self, request, context):
        observed = {}
        try:
            return await self._complete(request, context, observed)
        except BaseException as error:
            # Parsing or transport failure does not erase usage already reported.
            error.usage = observed.get("usage")
            error.stream_started = observed.get('stream_started', False)
            raise

    async def _complete(self, request, context, observed):
        if context.cancelled():
            raise asyncio.CancelledError()
        stream = await self.client.chat.completions.create(**payload(request, self.model))
        content, calls, usage, finish = [], {}, None, None
        try:
            async for chunk in stream:
                if context.cancelled():
                    raise asyncio.CancelledError()
                if chunk.usage is not None:
                    usage = {"input_tokens": chunk.usage.prompt_tokens, "output_tokens": chunk.usage.completion_tokens}
                    observed["usage"] = usage
                for choice in chunk.choices:
                    if choice.index != 0:
                        raise ValueError("multiple model choices are not supported")
                    if choice.finish_reason:
                        finish = choice.finish_reason
                    delta = choice.delta
                    if delta.content or delta.tool_calls or getattr(delta, 'reasoning_content', None):
                        observed['stream_started'] = True
                    if delta.content:
                        content.append(delta.content)
                        if context.on_event:
                            delivered = context.on_event({"type": "model.delta", "text": delta.content,
                                                          "attempt_id": request.attempt_id})
                            if inspect.isawaitable(delivered):
                                await delivered
                    for item in delta.tool_calls or ():
                        row = calls.setdefault(item.index, {"id": "", "name": "", "arguments": ""})
                        if item.id:
                            if row["id"] and row["id"] != item.id:
                                raise ValueError("inconsistent streamed tool call id")
                            row["id"] = item.id
                        if item.function:
                            row["name"] += item.function.name or ""
                            row["arguments"] += item.function.arguments or ""
        finally:
            await stream.close()
        if finish is None:
            raise ValueError("incomplete model stream")
        answer = "".join(content)
        if finish not in {"stop", "tool_calls"}:
            return ModelResponse(content=answer, usage=usage, finish_reason=finish)
        finals = [row for row in calls.values() if row["name"] == RESULT_TOOL]
        if finals:
            if request.response_schema is None:
                raise StructuredOutputError("structured output was not requested", reason="unexpected")
            if len(calls) != 1:
                raise StructuredOutputError("structured output must be the only call", reason="mixed")
            if not 1 <= len(finals[0]["id"]) <= 256:
                raise StructuredOutputError("invalid result call identity")
            try:
                value = decode_result(finals[0]["arguments"])
            except ValueError:
                raise StructuredOutputError("invalid structured output JSON", reason="invalid_json") from None
            if not isinstance(value, dict):
                raise StructuredOutputError("structured output must be an object", reason="not_object")
            error = next(Draft202012Validator(request.response_schema).iter_errors(value), None)
            if error is not None:
                raise StructuredOutputError("structured output does not match schema", reason="schema",
                                            rule=error.validator)
            return ModelResponse(content=json.dumps(value, ensure_ascii=False), structured=value, usage=usage)
        if request.response_schema is not None and not calls:
            raise StructuredOutputError("model omitted required structured output", reason="missing")
        parsed = []
        for index in sorted(calls):
            row = calls[index]
            arguments = json.loads(row["arguments"])
            if not isinstance(arguments, dict):
                raise ValueError("tool arguments must be a JSON object")
            parsed.append(ToolCall(id=row["id"], name=row["name"], arguments=arguments))
        if len({call.id for call in parsed}) != len(parsed):
            raise ValueError("duplicate tool call id")
        return ModelResponse(content=answer, tool_calls=parsed, usage=usage, finish_reason=finish)
