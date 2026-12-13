"""Explicit benchmark-only provider options; production model defaults stay intact."""
from copy import deepcopy
from dataclasses import dataclass, field
import json
import os
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

from finance_multiagent.infrastructure.models.client import NativeChatModel
from finance_multiagent.infrastructure.models.openai import OpenAIBackend, payload


def settings():
    mode = os.getenv('MODEL_THINKING') or 'provider_default'
    if mode not in {'provider_default', 'disabled', 'enabled'}:
        raise ValueError('MODEL_THINKING must be enabled, disabled or provider_default')
    result = {'thinking': mode}
    if mode == 'enabled':
        effort = os.getenv('MODEL_REASONING_EFFORT', 'high')
        if effort not in {'low', 'high', 'max'}:
            raise ValueError('MODEL_REASONING_EFFORT must be low, high or max')
        result['reasoning_effort'] = effort
    return result


class _ProtocolStream:
    """Collect provider-only protocol state; expose only timing/counts to telemetry."""
    def __init__(self, stream, fragments, metrics, started):
        self.stream, self.fragments, self.metrics, self.started = stream, fragments, metrics, started

    async def __aiter__(self):
        async for chunk in self.stream:
            elapsed = round((monotonic() - self.started) * 1000)
            self.metrics.setdefault('first_chunk_ms', elapsed)
            if chunk.usage is not None:
                details = getattr(chunk.usage, 'completion_tokens_details', None)
                count = getattr(details, 'reasoning_tokens', None)
                if isinstance(count, int):
                    self.metrics['reasoning_tokens'] = count
            for choice in chunk.choices:
                delta = choice.delta
                reasoning = getattr(delta, 'reasoning_content', None)
                if reasoning:
                    self.fragments.append(reasoning)
                    self.metrics.setdefault('first_reasoning_ms', elapsed)
                if delta.content or delta.tool_calls:
                    self.metrics.setdefault('first_output_ms', elapsed)
            yield chunk

    async def close(self):
        await self.stream.close()


@dataclass(frozen=True)
class OfficialDeepSeekModel(NativeChatModel):
    """Per-run adapter; private thinking history is not checkpointed or logged.

    A fresh benchmark run owns this instance. An interrupted run is never resumed
    without its protocol history; the experiment runner already skips started runs.
    """
    thinking: str = 'disabled'
    reasoning_effort: str = 'high'
    _history: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    metrics: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    @staticmethod
    def _key(message):
        return (tuple(c['id'] for c in message.get('tool_calls', [])), message.get('content') or '')

    def _expanded(self, request):
        messages = deepcopy(request.messages)
        if self.thinking == 'enabled':
            for message in messages:
                if message.get('role') == 'assistant':
                    key = self._key(message)
                    if key not in self._history:
                        raise ValueError('provider thinking history unavailable; cannot resume this run')
                    message['reasoning_content'] = self._history[key]
        return request.override(messages=messages)

    def _options(self):
        return {'thinking': {'type': self.thinking},
                **({'reasoning_effort': self.reasoning_effort} if self.thinking == 'enabled' else {})}

    def _wire_options(self, wire):
        options = self._options()
        if self.thinking == 'enabled' and 'tool_choice' in wire:
            options['tool_choice'] = 'auto'
        return options

    def request_size(self, request):
        wire = payload(self._expanded(request), self.model)
        wire.update(self._wire_options(wire))
        return len(json.dumps(wire, ensure_ascii=False, allow_nan=False).encode()) + 256

    async def complete(self, request, context):
        from openai import AsyncOpenAI, APIConnectionError
        expanded = self._expanded(request)
        fragments = []
        self.metrics.clear()
        started = monotonic()
        try:
            async with AsyncOpenAI(api_key=self.api_key, base_url=self.base_url,
                                   timeout=self.timeout, max_retries=0) as client:
                async def create(**kwargs):
                    kwargs['extra_body'] = {'thinking': {'type': self.thinking}}
                    if self.thinking == 'enabled':
                        kwargs['reasoning_effort'] = self.reasoning_effort
                        if 'tool_choice' in kwargs:
                            kwargs['tool_choice'] = 'auto'
                    stream = await client.chat.completions.create(**kwargs)
                    return _ProtocolStream(stream, fragments, self.metrics, started)
                configured = SimpleNamespace(max_retries=0, chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
                response = await OpenAIBackend(configured, model=self.model).complete(expanded, context)
                if self.thinking == 'enabled':
                    message = {'content': response.content, 'tool_calls': [c.model_dump() for c in response.tool_calls]}
                    self._history[self._key(message)] = ''.join(fragments)
                self.metrics['elapsed_ms'] = round((monotonic() - started) * 1000)
                return response
        except APIConnectionError as error:
            failure = ConnectionError('model transport unavailable')
            failure.usage = getattr(error, 'usage', None)
            failure.stream_started = getattr(error, 'stream_started', False)
            raise failure from error


def configured_model():
    options = settings()
    if options['thinking'] != 'provider_default':
        if urlsplit(os.environ['MODEL_URL']).hostname != 'api.deepseek.com':
            raise ValueError('explicit thinking benchmark adapter is limited to api.deepseek.com')
        model_type = OfficialDeepSeekModel
    else:
        model_type = NativeChatModel
    extra = options if model_type is OfficialDeepSeekModel else {}
    return model_type(model=os.environ['MODEL_STANDARD'], api_key=os.environ['MODEL_KEY'],
                      base_url=os.environ['MODEL_URL'], timeout=90, **extra)
