"""Run through stdin inside the isolated API container."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, text

from finance_multiagent.application.runtime import run_agent
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.application.operations import model_budget as budget_service
from finance_multiagent.shared.clock import now


def main():
    budget_service.require_tier = lambda _: {"price_per_mtok": "100", "model_name": "fixture"}
    ws_id, plan_id = uuid4(), uuid4()
    with session_factory()() as session:
        stamp = now()
        session.add(Workspace(id=ws_id, owner_id=LOCAL_USER_ID, name="budget-test-"+ws_id.hex,
                               status="active", pinned=False, tickers=[], last_activity_at=stamp,
                               created_at=stamp, updated_at=stamp, version=1, turn_limit_cny=Decimal("1"),
                               turn_warn_cny=Decimal("0.9")))
        session.commit()
    budget = budget_service.ModelBudget(ws_id, "fixture", plan_id=plan_id)
    gate = Barrier(2)

    def reserve(_):
        key = uuid4()
        gate.wait()
        try:
            budget.reserve(key, "standard", 4000, 3000)
        except DomainError as error:
            assert error.code == "budget_exceeded"
            return None
        return key

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = [key for key in pool.map(reserve, range(2)) if key]
    assert len(accepted)==1
    budget.settle(accepted[0], 2000, 1000, 10)
    budget.settle(accepted[0], 2000, 1000, 10)

    model = FakeMessagesListChatModel(responses=[AIMessage(content="ready", usage_metadata={
        "input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
    })])
    answer, usage, _ = run_agent(mode="turn", tools=[], checkpoint_thread="budget-"+ws_id.hex,
                                 user_text="small test", on_token=lambda *_: None,
                                 should_stop=lambda: False, model=model, saver=InMemorySaver(), budget=budget)
    assert answer == "ready" and usage["prompt_tokens"]==1000
    unknown = uuid4()
    budget.reserve(unknown, "standard", 1000, 1000)
    budget.mark_unknown(unknown)
    with session_factory()() as session:
        entries = list(session.scalars(select(CostLedger).where(CostLedger.plan_id == plan_id)))
        assert len(entries)==2 and sum(row.cost_cny for row in entries)==Decimal("0.41")
        assert session.execute(text(
            "SELECT id, usage_unknown FROM model_budget_reservations WHERE scope=:plan"
        ), {"plan":str(plan_id)}).one() == (unknown, True)
    print("PASS B06 real PG concurrent preauthorization, LangChain callbacks, settlement and unknown usage")


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
