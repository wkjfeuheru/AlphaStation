from typing import Protocol

class BudgetLedger(Protocol):
    def reserve(self, call_id, tier, prompt_tokens, max_output_tokens): ...
    def settle(self, call_id, prompt_tokens, completion_tokens, elapsed_ms): ...
    def mark_unknown(self, call_id): ...


class ToolInvoker(Protocol):
    async def invoke(self, spec, call, context): ...

from dataclasses import dataclass
from uuid import UUID

@dataclass(frozen=True)
class ApprovalView:
    id: UUID
    status: str
