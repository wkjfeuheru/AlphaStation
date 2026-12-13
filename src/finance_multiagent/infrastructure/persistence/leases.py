"""Fence checkpoint reads/writes with the existing transaction-scoped run lease."""
from uuid import UUID

from sqlalchemy.orm import Session

from finance_multiagent.shared.errors import DomainError


def checkpoint_guard(budget, namespace, stopped, *, task_guard, root_guard, turn_guard):
    def guard(connection):
        if stopped():
            raise DomainError("stale_execution", "执行租约已失效")
        with Session(bind=connection, join_transaction_mode="rollback_only") as session:
            if budget.task_identity:
                task_guard(session, budget.task_identity)
            elif budget.root_identity:
                root_guard(session, budget.root_identity)
            elif budget.turn_id:
                from finance_multiagent.infrastructure.persistence.models.models import Turn
                turn = session.get(Turn, budget.turn_id)
                token = UUID(namespace.rsplit(":", 1)[-1])
                turn_guard(session, turn, token)
    return guard
