"""Per-request campaign guard for the existing native agent model."""

from time import monotonic
from ..harness.dataset import digest, write_json
from .dataset import parse
from .providers import FLASH
from .budget import BudgetStop
from finance_multiagent.harness.runtime.session_logs import sanitize
from finance_multiagent.harness.core.contracts import ModelResponse
from finance_multiagent.infrastructure.models.openai import payload


class GuardedModel:
    def __init__(self, backend, ledger, phase, run_id):
        self.backend, self.ledger, self.phase, self.run_id = (
            backend,
            ledger,
            phase,
            run_id,
        )
        self.counter = 0
        if backend.model != FLASH:
            raise ValueError("unexpected model")

    def request_size(self, request):
        return self.backend.request_size(request)

    async def complete(self, request, context):
        self.counter += 1
        key = digest([self.phase, self.run_id, self.counter])
        path = self.ledger.path.parent / "receipts" / (key + ".json")
        signature = digest(payload(request, FLASH))
        prior, started = self.ledger.reserve_for_send(
            self.phase,
            key,
            FLASH,
            signature,
            self.request_size(request) + 1024,
            request.max_output_tokens,
        )
        if prior:
            doc = parse(path.read_text(encoding="utf8"))
            if digest(doc) != prior or doc.get("error"):
                raise BudgetStop("failed or inconsistent receipt")
            return ModelResponse.model_validate(doc["response"])
        start = monotonic()
        try:
            response = await self.backend.complete(request, context)
        except BaseException as exc:
            usage = getattr(exc, "usage", None)
            if usage:
                self.save(
                    key,
                    path,
                    signature,
                    usage,
                    start,
                    started,
                    error=type(exc).__name__,
                )
            else:
                self.ledger.unknown(key)
            raise
        if not response.usage:
            self.ledger.unknown(key)
            raise BudgetStop("missing model usage")
        self.save(
            key,
            path,
            signature,
            response.usage,
            start,
            started,
            response=response.model_dump(mode="json"),
        )
        return response

    def save(self, key, path, signature, usage, start, started, **result):
        data = dict(
            request_hash=signature,
            model=FLASH,
            usage=usage,
            elapsed=monotonic() - start,
            **sanitize(result),
        )
        write_json(path, data)
        self.ledger.settle(
            key,
            usage["input_tokens"],
            usage["output_tokens"],
            digest(data),
            started=started,
        )
