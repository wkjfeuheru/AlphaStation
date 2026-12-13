import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research.direct_plan import build_direct_plan


def test_direct_plan_has_one_leader_task_and_research_grant():
    plan, task = build_direct_plan(
        rationale="单标的财务查询",
        inputs={"ticker": "600519.SH", "as_of": "2026-11-20", "question": "收盘价"},
    )
    assert plan["source"] == "direct"
    assert plan["template_name"] is None
    assert plan["completion_policy"] == {"mode": "all_tasks"}
    assert task["kind"] == "agent"
    assert task["profile"] == "leader"
    assert task["task_key"] == "research"
    assert "orchestrate" not in task["tool_grant"]["capabilities"]
    assert set(task["tool_grant"]["capabilities"]) == {
        "data.market", "data.financial", "data.disclosure", "data.industry", "data.macro", "data.news",
        "files", "compute", "skill",
    }


def test_direct_request_rejects_a_caller_supplied_task_graph():
    with pytest.raises(DomainError) as caught:
        build_direct_plan(rationale="理由", inputs={"question": "价格"}, tasks=[{"task_key": "fetch"}])
    assert caught.value.code == "direct_task_invalid"


def test_non_direct_modes_are_not_executed_in_this_stage():
    with pytest.raises(DomainError) as caught:
        build_direct_plan(rationale="理由", inputs={"question": "价格"}, source="delegated")
    assert caught.value.code == "not_implemented"
