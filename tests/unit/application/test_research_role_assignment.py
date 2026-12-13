"""Research methods must remain executable without the retired domain profile."""
import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research import roles as roles
from finance_multiagent.application.research import workflows as task_graph


@pytest.mark.parametrize(("role", "skill"), [
    ("industry_analyst", "macro_research"),
    ("financial_analyst", "company_research"),
])
def test_research_method_can_be_narrowed_and_denied(role, skill):
    definition = roles.active(role)
    assert roles.narrow(definition, {"skills": [skill]})["skills"] == [skill]
    assert roles.narrow(definition, {"skills": [skill], "deny": [skill]})["skills"] == []
    with pytest.raises(DomainError):
        roles.narrow(roles.active("reviewer"), {"skills": [skill]})


def test_retired_domain_cannot_assemble_or_authorize():
    from finance_multiagent.agents.prompts import assemble
    with pytest.raises(DomainError):
        assemble(profile="domain-research", role_mode="task")
    with pytest.raises(DomainError):
        task_graph.capabilities("domain-research", None)


def test_report_research_nodes_use_executable_current_roles():
    import yaml
    from finance_multiagent.application.research.skill_bundles import pack_files
    from finance_multiagent.agents.skill_catalog import CATALOG
    from finance_multiagent.agents.prompts import assemble
    template = yaml.safe_load(pack_files("report_comment")[0]["workflow.yaml"])
    graph = task_graph.workflow_graph(template, ["macro_memo", "industry_memo", "domain_memo"])
    expected = {"macro_memo": "industry_analyst", "industry_memo": "industry_analyst",
                "domain_memo": "financial_analyst"}
    for task in graph:
        if task["task_key"] not in expected:
            continue
        assert task["profile"] == expected[task["task_key"]]
        assert set(CATALOG[task["skill"]][2]) <= task_graph.capabilities(task["profile"], None)
        assert task["profile"] in CATALOG[task["skill"]][1]
        prompt, _ = assemble(profile=task["profile"], role_mode="task")
        assert roles.active(task["profile"]).instructions in prompt


def test_company_data_access_obeys_role_tools_and_task_deny():
    from finance_multiagent.application.sources.surface import classify_tool
    enabled = [classify_tool("iwencai", name) for name in
               ("query_basicinfo_data", "query_market_data", "query_industry_data")]
    visible = task_graph.effective_tools("financial_analyst", None, enabled)
    assert {t.original_name for t in visible} == {"query_basicinfo_data", "query_industry_data"}
    visible = task_graph.effective_tools("financial_analyst",
        {"deny": ["iwencai::query_industry_data"]}, enabled)
    assert {t.original_name for t in visible} == {"query_basicinfo_data"}


def test_delegated_supplement_requires_explicit_role(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from finance_multiagent.application.research import supplemental
    monkeypatch.setattr(supplemental.plans, "event", lambda *args: None)
    monkeypatch.setattr(supplemental.plans, "append_research", lambda *args: None)
    with pytest.raises(DomainError) as exc:
        supplemental.apply(None, SimpleNamespace(source="delegated"), SimpleNamespace(id=uuid4()),
                           [{"bundle": "company_research", "reason": "补充经营分析"}])
    assert exc.value.code == "invalid_argument"
