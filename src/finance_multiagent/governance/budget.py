from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from time import monotonic

from langchain_core.callbacks import BaseCallbackHandler
from sqlalchemy import func, select, text

from finance_multiagent.agent import require_tier
from finance_multiagent.db.models import CostLedger, Turn, Workspace
from finance_multiagent.db.session import session_factory
from ..core.domain import DomainError
from .access import network_admin
from ..core.clock import now


def reservation_ttl_hours():
    raw = os.getenv("FMA_BUDGET_RESERVATION_TTL_HOURS", "24")
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise DomainError("internal_error", "预算预留 TTL 配置无效") from None


def assess_budget(used, incoming, warn, limit):
    total = Decimal(used) + Decimal(incoming)
    if total > Decimal(limit):
        return "stop"
    if total >= Decimal(warn):
        return "warn"
    return "ok"


def ledger_cost(*, tier, model_name, prompt_tokens, completion_tokens, price_per_mtok, duration_ms):
    tokens = Decimal(prompt_tokens + completion_tokens)
    cost = (tokens / Decimal(1_000_000) * Decimal(price_per_mtok)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return {
        "model_tier": tier, "model_name": model_name,
        "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
        "duration_ms": duration_ms, "cost_cny": format(cost, "f"),
    }


class ModelBudget:
    def __init__(self, workspace_id, agent, *, turn_id=None, plan_id=None, task_run_id=None, job_id=None, closure=False):
        self.workspace_id = workspace_id
        self.agent = agent
        self.turn_id = turn_id
        self.plan_id = plan_id
        from ..runtime.tasks.execution_context import owner_columns
        owner = owner_columns(plan_id, task_run_id)
        self.task_run_id = owner['task_run_id']
        self.plan_run_id = owner['plan_run_id']
        from ..runtime.tasks.execution_context import ROOT_OWNER, TASK_OWNER
        self.root_identity = ROOT_OWNER.get() if self.plan_run_id else None
        self.task_identity = TASK_OWNER.get() if self.task_run_id else None
        self.closure = closure
        self.job_id = job_id
        self.scope = str(turn_id or plan_id or job_id)
        self.ledger_scope = CostLedger.turn_id == turn_id if turn_id else CostLedger.plan_id == plan_id
        if job_id is not None:
            self.ledger_scope = CostLedger.job_id == job_id

    def _lock(self, session):
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 60221))"),
                        {"scope": self.scope})

    def _spent(self, session, extra=None):
        stmt = select(func.coalesce(func.sum(CostLedger.cost_cny), 0)).where(self.ledger_scope)
        if extra is not None:
            stmt = stmt.where(extra)
        return session.scalar(stmt)

    def _held(self, session, task_only=False):
        query = "SELECT coalesce(sum(cost_cny), 0) FROM model_budget_reservations WHERE scope = :scope"
        params = {"scope": self.scope}
        if task_only:
            query += " AND task_run_id = :task"
            params["task"] = self.task_run_id
        ttl = reservation_ttl_hours()
        if ttl > 0:
            query += " AND (NOT usage_unknown OR created_at >= :cutoff)"
            params["cutoff"] = now() - timedelta(hours=ttl)
        return session.scalar(text(query), params)

    def reserve(self, call_id, tier, prompt_tokens, max_output_tokens):
        config = require_tier(tier)
        price = Decimal(config["price_per_mtok"])
        ceiling = (Decimal(prompt_tokens + max_output_tokens) * price / 1_000_000).quantize(
            Decimal(".000001"), rounding=ROUND_HALF_UP
        )
        with session_factory()() as session:
            if self.plan_run_id or self.task_identity:
                from . import execution_budget as execution
                if self.task_identity:
                    from ..runtime.subagents.subagent_tools import task_scope
                    plan, _, _, _, _, _ = task_scope(session, self.task_identity)
                else:
                    from ..runtime.roots.root_execution import guard
                    plan, _ = guard(session, self.root_identity)
                execution.check_time(session, plan)
                execution.hold(session, self.plan_id, 'tokens', str(call_id), prompt_tokens + max_output_tokens, closure=self.closure)
                execution.hold(session, self.plan_id, 'cost_cny', str(call_id), ceiling, closure=self.closure)
            self._lock(session)
            workspace = session.get(Workspace, self.workspace_id)
            used = self._spent(session) + self._held(session)
            task_used = (
                self._spent(session, CostLedger.task_run_id == self.task_run_id)
                + self._held(session, task_only=True)
            ) if self.task_run_id else Decimal(0)
            if (used >= workspace.turn_limit_cny or used + ceiling > workspace.turn_limit_cny
                    or (self.task_run_id and (task_used >= 2 or task_used + ceiling > 2))):
                raise DomainError("budget_exceeded", "本次模型调用将超过研究预算")
            session.execute(text(
                "INSERT INTO model_budget_reservations(id,scope,task_run_id,plan_run_id,tier,model_name,price,cost_cny) "
                "VALUES (:id,:scope,:task,:root,:tier,:model,:price,:cost) ON CONFLICT(id) DO NOTHING"
            ), {"id": call_id, "scope": self.scope, "task": self.task_run_id, "tier": tier,
                "root": self.plan_run_id, "model": config["model_name"], "price": price, "cost": ceiling})
            session.commit()

    def mark_unknown(self, call_id):
        with session_factory()() as session:
            session.execute(text(
                "UPDATE model_budget_reservations SET usage_unknown = true WHERE id=:id AND scope=:scope"
            ), {"id": call_id, "scope": self.scope})
            session.commit()

    def settle(self, call_id, prompt_tokens, completion_tokens, duration_ms):
        with session_factory()() as session:
            if self.plan_run_id or self.task_identity:
                from .execution_budget import _lock
                _lock(session, self.plan_id)
            self._lock(session)
            held = session.execute(text(
                "DELETE FROM model_budget_reservations WHERE id=:id AND scope=:scope "
                "RETURNING tier,model_name,price"
            ), {"id": call_id, "scope": self.scope}).mappings().one_or_none()
            if held is None:
                return
            spent = self._spent(session)
            row = ledger_cost(tier=held["tier"], model_name=held["model_name"], prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens, price_per_mtok=held["price"],
                              duration_ms=duration_ms)
            amount = Decimal(row.pop("cost_cny"))
            if self.plan_run_id or self.task_identity:
                from . import execution_budget as execution
                execution.settle(session, self.plan_id, 'tokens', str(call_id), prompt_tokens + completion_tokens)
                execution.settle(session, self.plan_id, 'cost_cny', str(call_id), amount)
            session.add(CostLedger(id=call_id, workspace_id=self.workspace_id, turn_id=self.turn_id, job_id=self.job_id,
                                   plan_id=self.plan_id, task_run_id=self.task_run_id, plan_run_id=self.plan_run_id, agent=self.agent,
                                   cost_cny=amount, created_at=now(), **row))
            workspace = session.get(Workspace, self.workspace_id)
            total = spent + amount
            event = None
            if spent < workspace.turn_warn_cny <= total:
                event = self._warn(session, workspace, total)
            session.commit()
        if event:
            from finance_multiagent.events.store import publish_thread
            publish_thread(event[0], "budget.warning", event[1], persistent=True)

    def _warn(self, session, workspace, total):
        from finance_multiagent.events.store import append_event, lock_thread
        from ..core.ids import encode_id
        from .notifications import notify

        root = "#/workspace/" + encode_id("ws", workspace.id)
        turn = session.get(Turn, self.turn_id) if self.turn_id else None
        if not turn:
            notify(session, workspace.owner_id, "warn", "研究预算已达预警线", None, root)
            return None
        lock_thread(session, turn.thread_id)
        event = append_event(session, workspace_id=workspace.id, thread_id=turn.thread_id, turn_id=turn.id,
                             event_type="budget.warning", fields={
                                 "scope": "turn", "used": str(total), "limit": str(workspace.turn_limit_cny),
                                 "agent": self.agent,
                             })
        notify(session, workspace.owner_id, "warn", "研究预算已达预警线", None,
               root + "?thread=" + encode_id("th", turn.thread_id))
        return turn.thread_id, event


def release_unknown(session):
    ttl = reservation_ttl_hours()
    if ttl <= 0:
        return 0
    result = session.execute(
        text("""DELETE FROM model_budget_reservations r WHERE r.usage_unknown AND r.plan_run_id IS NULL
             AND r.created_at < :cutoff AND NOT EXISTS
             (SELECT 1 FROM subagent_instances i WHERE i.task_run_id = r.task_run_id)"""),
        {"cutoff": now() - timedelta(hours=ttl)},
    )
    return result.rowcount or 0


def unknown_summary(session, user):
    ttl = reservation_ttl_hours()
    params = {"uid": user.id}
    query = """
        SELECT count(*), coalesce(sum(r.cost_cny), 0)
        FROM model_budget_reservations r
        LEFT JOIN task_runs tr ON tr.id = r.task_run_id
        LEFT JOIN turns t ON r.task_run_id IS NULL AND r.scope = t.id::text
        LEFT JOIN plans p ON r.task_run_id IS NULL AND r.scope = p.id::text
        LEFT JOIN jobs j ON r.task_run_id IS NULL AND r.scope = j.id::text
        LEFT JOIN workspaces ws ON ws.id = coalesce(tr.workspace_id, t.workspace_id, p.workspace_id, j.workspace_id)
        WHERE r.usage_unknown = true
    """
    if not network_admin(user):
        query += " AND ws.owner_id = :uid"
    if ttl > 0:
        query += " AND r.created_at >= :cutoff"
        params["cutoff"] = now() - timedelta(hours=ttl)
    count, cost = session.execute(text(query), params).one()
    return {"count": int(count or 0), "cost_cny": cost or Decimal(0), "ttl_hours": ttl}


class UsageCallback(BaseCallbackHandler):
    raise_error = True
    run_inline = True

    def __init__(self, budget, tier, max_output_tokens):
        self.budget = budget
        self.tier = tier
        self.max_output_tokens = max_output_tokens
        self.started = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, invocation_params=None, **kwargs):
        from langchain_core.messages import messages_to_dict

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
        self.on_llm_end(response, run_id=run_id)
