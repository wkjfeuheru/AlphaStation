"""Model usage accounting against an injected atomic ledger."""
import json
from time import monotonic

class UsageCallback:
    raise_error = True
    run_inline = True

    def __init__(self, budget, tier, max_output_tokens):
        self.budget = budget
        self.tier = tier
        self.max_output_tokens = max_output_tokens
        self.started = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, invocation_params=None, **kwargs):
        from finance_multiagent.harness.core.messages import messages_to_dict

        request = [messages_to_dict(batch) for batch in messages]
        tools = (invocation_params or {}).get("tools", [])
        # A byte-based upper estimate includes prompt, message framing and bound tool schemas.
        size = len(json.dumps([request, tools], ensure_ascii=False, default=str).encode("utf-8")) + 256
        self.budget.reserve(run_id, self.tier, size, self.max_output_tokens)
        self.started[run_id] = monotonic()

    def on_llm_end(self, response, *, run_id, **kwargs):
        started = self.started.pop(run_id, None)
        if started is None:
            return
        batches = response.generations if response is not None else []
        usages = [meta for batch in batches for generation in batch
                  if (meta := getattr(getattr(generation, "message", None), "usage_metadata", None)) is not None]
        if usages:
            self.budget.settle(run_id, sum(meta["input_tokens"] for meta in usages),
                               sum(meta["output_tokens"] for meta in usages),
                               int((monotonic() - started) * 1000))
        else:
            self.budget.mark_unknown(run_id)

    def on_llm_error(self, error, *, run_id, response=None, **kwargs):
        usage = getattr(error, "usage", None)
        if usage is not None:
            started = self.started.pop(run_id, None)
            if started is not None:
                self.budget.settle(run_id, usage["input_tokens"], usage["output_tokens"],
                                   int((monotonic() - started) * 1000))
            return
        self.on_llm_end(response, run_id=run_id)

