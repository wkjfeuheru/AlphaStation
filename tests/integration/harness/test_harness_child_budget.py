import os
from concurrent.futures import ThreadPoolExecutor
import pytest

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


def test_child_allocations_share_parent_atomic_ledger_and_keep_unknown_holds(factory, planned):
    from integration.research.test_s3_subagents import seed
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research.planning import rows
    from finance_multiagent.infrastructure.persistence.execution_budget import hold
    from finance_multiagent.infrastructure.persistence.execution_budget import settle
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    from finance_multiagent.shared.errors import DomainError
    seed(factory, planned)
    with factory() as session:
        plan = root.locked(session, planned)
        profile = {**plan.root_spec.get("harness_profile", {}), "child_budget": {"tool_calls": "2"}}
        plan.root_spec = {**plan.root_spec, "harness_profile": profile}
        task = rows(session, plan)["alpha"].id
        parent_before = session.get(BudgetAccount, (planned, "tool_calls")).held
        session.commit()
    def reserve(index):
        with factory() as session:
            try:
                hold(session, planned, "tool_calls", f"child-test:{index}", 1, task_id=task)
                session.commit()
                return "held"
            except DomainError as error:
                assert error.code == "quota_exceeded" and error.details["scope"] == "subagent"
                return "denied"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(reserve, range(4)))
    assert results.count("held") == results.count("denied") == 2
    with factory() as session:
        assert session.get(BudgetAccount, (planned, "tool_calls")).held == parent_before + 2
        # No new wallet was created, and uncertain holds still occupy the child allocation.
        with pytest.raises(DomainError):
            hold(session, planned, "tool_calls", "child-test:retry", 1, task_id=task)
        session.rollback()
        first = results.index("held")
        settle(session, planned, "tool_calls", f"child-test:{first}", 0)
        session.commit()
    assert reserve(5) == "held"
