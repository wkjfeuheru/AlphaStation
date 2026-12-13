"""Apply the pilot policy at the reservation boundary, after the gateway window check."""

from benchmarks.harness.unpriced_budget import UnpricedModelBudget
from finance_multiagent.shared.errors import DomainError


class ExecutionBudget(UnpricedModelBudget):
    def __init__(self, *args, probe, **options):
        super().__init__(*args, **options)
        self.probe = probe

    def reserve(self, call_id, tier, prompt_tokens, max_output_tokens):
        # The gateway supplies the backend's original window bound, once per attempt.
        attempt = str(call_id)
        quote = self.probe.quote(attempt, prompt_tokens, max_output_tokens)
        execution = self.store.execution
        with self.store.sessions() as session:
            plan = self.store.authority(session, self)
            dimension = "execution_ms"
            try:
                execution.check_time(session, plan)
                dimension = "tokens"
                execution.hold(
                    session,
                    self.plan_id,
                    dimension,
                    attempt,
                    quote["required_tokens"],
                    closure=self.closure,
                )
            except DomainError as exc:
                if exc.code == "quota_exceeded":
                    # Read the account under the same plan lock as the rejected hold.
                    row = execution.account(session, self.plan_id, dimension)
                    limit = int(row.limit_amount)
                    reserve = 0 if self.closure else int(row.closure_reserve)
                    spent, held = int(row.spent), int(row.held)
                    fields = dict(
                        budget_limit=limit,
                        spent=spent,
                        held=held,
                        closure_reserve=reserve,
                    )
                    if dimension == "tokens":
                        remaining = limit - spent - held - reserve
                        fields.update(
                            spent_tokens=spent,
                            remaining_tokens=remaining,
                            shortfall=quote["required_tokens"] - remaining,
                        )
                    self.probe.reject(quote, dimension, "ledger", **fields)
                raise
            session.commit()
        self.probe.reservations[attempt] = quote
