"""Conversation input preparation with injected summary and archive backends."""
import json
from .history import _size, compact
from finance_multiagent.harness.core.messages import SystemMessage, from_wire, to_wire

class ConversationContextService:
    def __init__(self, thread_key, summarize, archive):
        self.thread_key, self.summarize, self.archive = thread_key, summarize, archive

    def prepare(self, request):
        from .service import allocate
        window = 200000
        overhead = (_size(SystemMessage(request.system_prompt)) +
                    len(json.dumps(request.tools, ensure_ascii=False).encode()) // 3 + 16 +
                    len(str(request.response_schema or "").encode()) // 3)
        def prepare_history(messages, limit):
            revised = compact([from_wire(m) for m in messages], self.thread_key,
                self.summarize, self.archive,
                window=window, reserve=window-limit)
            return [to_wire(m) for m in revised]
        revised = allocate(request.fragments, request.messages,
            budget=window-request.max_output_tokens-overhead,
            cost=lambda m: _size(from_wire(m)), prepare_history=prepare_history)
        return request.override(messages=revised, fragments=())

