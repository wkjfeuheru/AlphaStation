import json
import shutil

import pytest

from finance_multiagent.core.domain import DomainError


def test_role_templates_are_loaded_without_skills_and_pinned(tmp_path, monkeypatch):
    from finance_multiagent.runtime.subagents import subagent_roles as roles

    directory = tmp_path / "roles"
    shutil.copytree(roles.ROLE_FILE.parent, directory)
    monkeypatch.setattr(roles, "ROLE_FILE", directory / "roles.json")
    for row in json.loads(roles.ROLE_FILE.read_text(encoding="utf-8")):
        assert "instructions" not in row
        role = roles.active(row["id"])
        assert roles.narrow(role, {"skills": []})["skills"] == []
        template = directory / row["instructions_ref"]
        assert role.instructions == template.read_text(encoding="utf-8").strip()
        assert role.name in role.instructions

    risk = roles.active("risk")
    (directory / "risk.md").write_text("更新后的风险审查职责", encoding="utf-8")
    with pytest.raises(DomainError, match="版本"):
        roles.active("risk", risk.fingerprint)


@pytest.mark.parametrize("ref", ["../other.md", "reviewer.md", "missing.md"])
def test_role_rejects_wrong_prompt_reference(tmp_path, monkeypatch, ref):
    from finance_multiagent.runtime.subagents import subagent_roles as roles

    directory = tmp_path / "roles"
    shutil.copytree(roles.ROLE_FILE.parent, directory)
    path = directory / "roles.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    next(row for row in rows if row["id"] == "risk")["instructions_ref"] = ref
    path.write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(roles, "ROLE_FILE", path)
    with pytest.raises(DomainError):
        roles.catalog()


def test_only_seven_static_roles_are_publishable():
    from finance_multiagent.runtime.subagents.subagent_roles import catalog
    roles = catalog()
    assert set(roles) == {"data_researcher", "financial_analyst", "industry_analyst",
                         "valuation_analyst", "quantitative_analyst", "reviewer", "risk"}
    assert all(len(role.fingerprint) == 71 and role.instructions.strip() for role in roles.values())
    assert {role.id for role in roles.values() if "python.execute" in role.tools} == {"quantitative_analyst"}
    assert all(not any("::" in tool for tool in roles[r].tools) for r in ("reviewer", "risk"))


def test_explicit_empty_grant_never_expands_and_overreach_fails():
    from finance_multiagent.runtime.subagents.subagent_roles import catalog, narrow
    role = catalog()["reviewer"]
    assert narrow(role, {"tools": [], "skills": []}) == {"tools": [], "skills": []}
    assert "review.check" not in narrow(role, {"deny": ["review.check"]})["tools"]
    with pytest.raises(DomainError, match="白名单"):
        narrow(role, {"tools": ["financekb::search_research"]})


def test_reviewer_returns_unverifiable_without_numeric_evidence():
    from finance_multiagent.runtime.subagents.subagent_tools import compare_value
    assert compare_value({"amount": "12.50"}, ["amount"], "12.5") == "matched"
    assert compare_value({"amount": "12.50"}, ["amount"], "12.6") == "mismatch"
    assert compare_value({"amount": 12.5}, ["amount"], "12.5") == "unverifiable"
    assert compare_value({}, ["amount"], "12.5") == "unverifiable"

