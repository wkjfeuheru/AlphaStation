"""Benchmark-only token accounting when the user disables monetary budgeting.

Keep SQL ownership, checkpoint guards and token reservations. Never write fictitious
zero-price cost-ledger entries; the experiment journal reports monetary cost as null.
"""
from finance_multiagent.application.operations.model_budget import ModelBudget


class UnpricedModelBudget(ModelBudget):
    def remaining(self):
        return {k: v for k, v in super().remaining().items() if k != 'cost_cny'}

    def reserve(self, call_id, tier, prompt_tokens, max_output_tokens):
        with self.store.sessions() as session:
            plan = self.store.authority(session, self)
            self.store.execution.check_time(session, plan)
            self.store.execution.hold(session, self.plan_id, 'tokens', str(call_id),
                                      prompt_tokens + max_output_tokens, closure=self.closure)
            session.commit()

    def mark_unknown(self, call_id):
        # The SQL reservation stays held; the durable experiment journal marks unknown.
        return None

    def settle(self, call_id, prompt_tokens, completion_tokens, duration_ms):
        with self.store.sessions() as session:
            self.store.execution.settle(session, self.plan_id, 'tokens', str(call_id),
                                        prompt_tokens + completion_tokens)
            session.commit()
