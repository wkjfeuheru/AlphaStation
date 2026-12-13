"""Per-task monotonic spans. Nested spans are diagnostic and must not be added together."""

from contextlib import contextmanager
from time import monotonic


class TaskTiming:
    def __init__(self):
        self.start = monotonic()
        self.data = {"version": 1, "spans": [], "totals_ms": {}}

    def elapsed(self):
        return round((monotonic() - self.start) * 1000, 3)

    @contextmanager
    def measure(self, stage):
        start = self.elapsed()
        ok = False
        try:
            yield
            ok = True
        finally:
            duration = round(self.elapsed() - start, 3)
            self.data["spans"].append(
                dict(stage=stage, start_ms=start, duration_ms=duration, ok=ok)
            )
            totals = self.data["totals_ms"]
            totals[stage] = round(totals.get(stage, 0) + duration, 3)

    def finish(self, events):
        self.data["runner_ms"] = self.elapsed()
        self.data["sandbox_ms"] = {
            "submit": sum(e.get("submit_ms", 0) for e in events),
            "wait": sum(e.get("wait_ms", 0) for e in events),
            "cleanup": sum(
                e.get("elapsed_ms", 0) for e in events if e["type"] == "sandbox.cleaned"
            ),
            "cleanup_failures": sum(
                e["type"] == "sandbox.cleanup_failed" for e in events
            ),
        }


def timed_services(timing):
    """Bind timers to one run, including checkpoint stores created by scoped()."""
    from finance_multiagent.infrastructure.persistence.checkpoints import (
        SqlCheckpointStore,
    )
    from .ledger import ExecutionBudget

    class Checkpoints(SqlCheckpointStore):
        async def load(self, namespace):
            with timing.measure("checkpoint_load"):
                return await super().load(namespace)

        async def commit(self, namespace, state, expected_revision):
            with timing.measure("checkpoint_commit"):
                return await super().commit(namespace, state, expected_revision)

    class Budget(ExecutionBudget):
        def reserve(self, call_id, tier, prompt_tokens, max_output_tokens):
            with timing.measure("budget_reserve"):
                return super().reserve(call_id, tier, prompt_tokens, max_output_tokens)

        def settle(self, call_id, prompt_tokens, completion_tokens, duration_ms):
            with timing.measure("budget_settle"):
                return super().settle(
                    call_id, prompt_tokens, completion_tokens, duration_ms
                )

    return Checkpoints, Budget
