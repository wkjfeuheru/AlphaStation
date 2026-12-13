"""Model call scope and price estimation; the ledger performs atomic reserve and settlement."""
from decimal import Decimal, ROUND_HALF_UP
class ModelBudget:
    def __init__(self, workspace_id, agent, *, turn_id=None, plan_id=None, task_run_id=None, job_id=None, closure=False, store, tier_config):
        self.workspace_id = workspace_id
        self.agent = agent
        self.turn_id = turn_id
        self.plan_id = plan_id
        from finance_multiagent.harness.runtime.ownership import owner_columns
        owner = owner_columns(plan_id, task_run_id)
        self.task_run_id = owner['task_run_id']
        self.plan_run_id = owner['plan_run_id']
        from finance_multiagent.harness.runtime.ownership import ROOT_OWNER, TASK_OWNER
        self.root_identity = ROOT_OWNER.get() if self.plan_run_id else None
        self.task_identity = TASK_OWNER.get() if self.task_run_id else None
        self.closure = closure
        self.job_id = job_id
        self.scope = str(turn_id or plan_id or job_id)
        self.store, self.tier_config = store, tier_config
    def remaining(self):
        return self.store.remaining(self)
    def reserve(self, call_id, tier, prompt_tokens, max_output_tokens):
        config = self.tier_config(tier)
        price = Decimal(config["price_per_mtok"])
        ceiling = (Decimal(prompt_tokens + max_output_tokens) * price / 1_000_000).quantize(
            Decimal(".000001"), rounding=ROUND_HALF_UP
        )
        return self.store.reserve(self, call_id, tier, prompt_tokens, max_output_tokens, config, ceiling, price)
    def mark_unknown(self, call_id):
        return self.store.mark_unknown(self, call_id)
    def settle(self, call_id, prompt_tokens, completion_tokens, duration_ms):
        return self.store.settle(self, call_id, prompt_tokens, completion_tokens, duration_ms)
