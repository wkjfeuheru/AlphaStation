"""Native SDK adapter for synchronous application services and the async engine."""
import asyncio
from dataclasses import dataclass, replace
from types import SimpleNamespace
from uuid import uuid4

from finance_multiagent.harness.core.contracts import ModelRequest
from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.messages import AIMessage
from finance_multiagent.harness.core.messages import from_wire
from finance_multiagent.harness.core.messages import to_wire
from .openai import OpenAIBackend


@dataclass(frozen=True)
class NativeChatModel:
    model: str
    api_key: str
    base_url: str
    timeout: float = 90
    max_output_tokens: int = 4096
    schema: object = None
    include_raw: bool = False

    def bind(self, *, max_tokens=None, **settings):
        if settings:
            raise ValueError("unsupported model settings: " + ", ".join(settings))
        return replace(self, max_output_tokens=max_tokens or self.max_output_tokens)

    def with_structured_output(self, schema, *, include_raw=False, method="function_calling"):
        if method != "function_calling":
            raise ValueError("only native function calling is supported")
        return replace(self, schema=schema, include_raw=include_raw)

    def request_size(self, request):
        # Payload construction is shared with the streaming transport.
        return OpenAIBackend(SimpleNamespace(max_retries=0), model=self.model).request_size(request)

    async def complete(self, request, context):
        from openai import AsyncOpenAI, APIConnectionError
        try:
            async with AsyncOpenAI(api_key=self.api_key, base_url=self.base_url,
                                   timeout=self.timeout, max_retries=0) as client:
                return await OpenAIBackend(client, model=self.model).complete(request, context)
        except APIConnectionError as error:
            failure = ConnectionError("model transport unavailable")
            failure.usage = getattr(error, "usage", None)
            failure.stream_started = getattr(error, 'stream_started', False)
            raise failure from error

    def invoke(self, messages, config=None):
        """Compatibility for existing extraction/summary services, with real accounting.

        No implicit SDK retry: each physical request belongs to the caller's ledger.
        """
        callbacks = (config or {}).get("callbacks", [])
        wire = [to_wire(m) for m in messages]
        schema = self.schema.model_json_schema() if hasattr(self.schema, "model_json_schema") else self.schema
        request = ModelRequest(messages=wire, tools=[], response_schema=schema,
                               max_output_tokens=self.max_output_tokens, attempt_id=str(uuid4()))
        identity = uuid4()
        context = RuntimeContext(RunContext("service", "service", str(identity), str(identity), "service"))
        for callback in callbacks:
            callback.on_chat_model_start({}, [[from_wire(m) for m in wire]], run_id=identity,
                                         invocation_params={"tools": [schema] if schema else []})
        try:
            response = asyncio.run(self.complete(request, context))
        except BaseException as exc:
            for callback in callbacks:
                callback.on_llm_error(exc, run_id=identity)
            raise
        message = AIMessage(content=response.content, usage_metadata=response.usage,
                            tool_calls=[c.model_dump() for c in response.tool_calls])
        result = SimpleNamespace(generations=[[SimpleNamespace(message=message)]])
        for callback in callbacks:
            callback.on_llm_end(result, run_id=identity)
        if response.finish_reason not in {"stop", "tool_calls"}:
            raise ValueError("incomplete model response: " + response.finish_reason)
        if self.schema is None:
            return message
        parsed = (self.schema.model_validate(response.structured) if hasattr(self.schema, "model_validate")
                  else response.structured)
        return {"raw": message, "parsed": parsed, "parsing_error": None} if self.include_raw else parsed
