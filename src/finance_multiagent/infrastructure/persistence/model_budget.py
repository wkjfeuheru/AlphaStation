"""Atomic model reservation/settlement against the original execution and cost ledgers."""
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import func, select, text
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.capabilities.budget.policy import ledger_cost
class ModelBudgetStore:
    def __init__(self, *, sessions, ttl, execution, authority, warn, publish):
        self.sessions, self.ttl, self.execution = sessions, ttl, execution
        self.authority, self.warn, self.publish = authority, warn, publish
    @staticmethod
    def ledger_scope(scope):
        value = CostLedger.turn_id == scope.turn_id if scope.turn_id else CostLedger.plan_id == scope.plan_id
        if scope.job_id is not None:
            value = CostLedger.job_id == scope.job_id
        return value
    def _lock(self, scope, session):
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 60221))"),
                        {"scope": scope.scope})

    def remaining(self, scope):
        """A prompt projection, never a substitute for atomic reservation checks."""
        with self.sessions() as session:
            if scope.plan_run_id or scope.task_identity:
                plan = self.authority(session, scope)
                self.execution.check_time(session, plan)
                return {row.dimension: str(max(Decimal(0), row.limit_amount - row.spent - row.held -
                        (0 if scope.closure else row.closure_reserve)))
                        for row in session.scalars(select(BudgetAccount).where(BudgetAccount.plan_id == scope.plan_id))
                        if row.limit_amount is not None}
            workspace = session.get(Workspace, scope.workspace_id)
            return {"cost_cny": str(max(Decimal(0), workspace.turn_limit_cny - self._spent(scope, session) - self._held(scope, session)))}

    def _spent(self, scope, session, extra=None):
        stmt = select(func.coalesce(func.sum(CostLedger.cost_cny), 0)).where(self.ledger_scope(scope))
        if extra is not None:
            stmt = stmt.where(extra)
        return session.scalar(stmt)

    def _held(self, scope, session, task_only=False):
        query = "SELECT coalesce(sum(cost_cny), 0) FROM model_budget_reservations WHERE scope = :scope"
        params = {"scope": scope.scope}
        if task_only:
            query += " AND task_run_id = :task"
            params["task"] = scope.task_run_id
        ttl = self.ttl()
        if ttl > 0:
            query += " AND (NOT usage_unknown OR created_at >= :cutoff)"
            params["cutoff"] = now() - timedelta(hours=ttl)
        return session.scalar(text(query), params)

    def reserve(self, scope, call_id, tier, prompt_tokens, max_output_tokens, config, ceiling, price):
        with self.sessions() as session:
            if scope.plan_run_id or scope.task_identity:
                plan = self.authority(session, scope)
                self.execution.check_time(session, plan)
                self.execution.hold(session, scope.plan_id, 'tokens', str(call_id), prompt_tokens + max_output_tokens, closure=scope.closure)
                self.execution.hold(session, scope.plan_id, 'cost_cny', str(call_id), ceiling, closure=scope.closure)
            self._lock(scope, session)
            limits = getattr(scope, 'background_limits', None)
            if limits:
                session.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 71305))'),
                                {'key':str(scope.workspace_id)})
                held = self._held(scope, session)
                if self._spent(scope,session)+held+ceiling > Decimal(limits['job_cost']):
                    raise DomainError('memory_budget_exceeded','后台记忆作业费用额度不足')
                since = now().replace(hour=0,minute=0,second=0,microsecond=0)
                spent = session.scalar(select(func.coalesce(func.sum(CostLedger.cost_cny),0)).where(
                    CostLedger.workspace_id==scope.workspace_id, CostLedger.created_at>=since))
                reserved = session.scalar(text("""SELECT coalesce(sum(r.cost_cny),0) FROM model_budget_reservations r
                    JOIN memory_generation_jobs j ON r.scope=j.id::text WHERE j.workspace_id=:workspace"""),
                    {'workspace':scope.workspace_id})
                if spent+reserved+ceiling > Decimal(limits['daily_cost']):
                    raise DomainError('memory_budget_exceeded','工作区当日后台记忆费用额度不足')
            # Managed research uses its versioned, extendable execution account.
            # The workspace default remains the cap for chat and standalone jobs.
            if not (scope.plan_run_id or scope.task_identity):
                workspace = session.get(Workspace, scope.workspace_id)
                used = self._spent(scope, session) + self._held(scope, session)
                if used >= workspace.turn_limit_cny or used + ceiling > workspace.turn_limit_cny:
                    raise DomainError("budget_exceeded", "本次模型调用将超过研究预算")
            session.execute(text(
                "INSERT INTO model_budget_reservations(id,scope,task_run_id,plan_run_id,tier,model_name,price,cost_cny) "
                "VALUES (:id,:scope,:task,:root,:tier,:model,:price,:cost) ON CONFLICT(id) DO NOTHING"
            ), {"id": call_id, "scope": scope.scope, "task": scope.task_run_id, "tier": tier,
                "root": scope.plan_run_id, "model": config["model_name"], "price": price, "cost": ceiling})
            session.commit()

    def mark_unknown(self, scope, call_id):
        with self.sessions() as session:
            session.execute(text(
                "UPDATE model_budget_reservations SET usage_unknown = true WHERE id=:id AND scope=:scope"
            ), {"id": call_id, "scope": scope.scope})
            session.commit()

    def settle(self, scope, call_id, prompt_tokens, completion_tokens, duration_ms):
        with self.sessions() as session:
            if scope.plan_run_id or scope.task_identity:
                self.execution._lock(session, scope.plan_id)
            self._lock(scope, session)
            if getattr(scope,'background_limits',None):
                session.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 71305))'),
                                {'key':str(scope.workspace_id)})
            held = session.execute(text(
                "DELETE FROM model_budget_reservations WHERE id=:id AND scope=:scope "
                "RETURNING tier,model_name,price"
            ), {"id": call_id, "scope": scope.scope}).mappings().one_or_none()
            if held is None:
                return
            spent = self._spent(scope, session)
            row = ledger_cost(tier=held["tier"], model_name=held["model_name"], prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens, price_per_mtok=held["price"],
                              duration_ms=duration_ms)
            amount = Decimal(row.pop("cost_cny"))
            if scope.plan_run_id or scope.task_identity:
                self.execution.settle(session, scope.plan_id, 'tokens', str(call_id), prompt_tokens + completion_tokens)
                self.execution.settle(session, scope.plan_id, 'cost_cny', str(call_id), amount)
            session.add(CostLedger(id=call_id, workspace_id=scope.workspace_id, turn_id=scope.turn_id, job_id=scope.job_id,
                                   plan_id=scope.plan_id, task_run_id=scope.task_run_id, plan_run_id=scope.plan_run_id, agent=scope.agent,
                                   cost_cny=amount, created_at=now(), **row))
            workspace = session.get(Workspace, scope.workspace_id)
            total = spent + amount
            event = None
            if spent < workspace.turn_warn_cny <= total:
                event = self.warn(session, scope, workspace, total)
            session.commit()
        if event:
            self.publish(event[0], "budget.warning", event[1], persistent=True)

