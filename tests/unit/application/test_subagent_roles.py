import json
import shutil

import pytest

from finance_multiagent.shared.errors import DomainError


def test_role_templates_are_loaded_without_skills_and_pinned(tmp_path, monkeypatch):
    from finance_multiagent.application.research import roles as roles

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
    from finance_multiagent.application.research import roles as roles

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
    from finance_multiagent.application.research.roles import catalog
    roles = catalog()
    assert set(roles) == {"data_researcher", "financial_analyst", "industry_analyst",
                         "valuation_analyst", "quantitative_analyst", "reviewer", "risk"}
    assert all(len(role.fingerprint) == 71 and role.instructions.strip() for role in roles.values())
    assert all({"read", "write", "edit", "bash"} <= set(role.tools) for role in roles.values())
    assert all(not any("::" in tool for tool in roles[r].tools) for r in ("reviewer", "risk"))


def test_explicit_empty_grant_never_expands_and_overreach_fails():
    from finance_multiagent.application.research.roles import catalog
    from finance_multiagent.application.research.roles import narrow
    role = catalog()["reviewer"]
    assert narrow(role, {"tools": [], "skills": []}) == {"tools": [], "skills": []}
    assert "review.check" not in narrow(role, {"deny": ["review.check"]})["tools"]
    with pytest.raises(DomainError, match="白名单"):
        narrow(role, {"tools": ["financekb::search_research"]})


def test_explicit_deny_also_removes_resident_core_tools():
    from finance_multiagent.application.research.roles import catalog
    from finance_multiagent.application.research.roles import narrow
    granted = narrow(catalog()["reviewer"], {"deny": ["bash", "write", "edit"]})
    assert granted["tools"] == ["read", "review.check"]


def test_live_root_deny_revokes_resident_core_tools():
    from types import SimpleNamespace
    from finance_multiagent.application.research import roles as roles
    from finance_multiagent.application.research import agent_tools as tools
    role = roles.catalog()["reviewer"]
    plan = SimpleNamespace(root_spec={"tool_grant": {"deny": ["write"]}, "skill_grant": []})
    registration = SimpleNamespace(role_id=role.id, role_fingerprint=role.fingerprint,
                                   grant={"tools": ["read", "write"], "skills": []})
    effective = tools.effective(None, plan, registration)
    assert set(effective["tools"]) == {"read"}


def test_previously_captured_core_tool_is_hidden_after_revocation():
    from types import SimpleNamespace
    from finance_multiagent.application.research import agent_tools as tools
    plan = SimpleNamespace(root_spec={"tool_grant": {"deny": ["write"]}})
    instance = SimpleNamespace(effective_grant={"tools": {
        "read": tools.tool_contract(plan, "read"), "write": tools.tool_contract(plan, "write")}})
    assert set(tools.live_tools(None, plan, instance)) == {"read"}


def test_subagent_tool_surface_does_not_restore_omitted_core_tools(monkeypatch):
    from contextlib import nullcontext
    from finance_multiagent.application.workspaces import tools as core_tools
    from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
    from finance_multiagent.application.research import agent_tools as tools
    monkeypatch.setattr(tools, "session_factory", lambda: lambda: nullcontext(None))
    monkeypatch.setattr(tools, "task_scope", lambda *args: (None, None, None, None, None, None))
    monkeypatch.setattr(tools, "live_tools", lambda *args: {"read": ("read", {}, "version", None)})
    monkeypatch.setattr(core_tools, "for_owner", lambda *args: [
        ToolCall(name, name, {}, lambda args: name) for name in ("read", "write", "edit", "bash")])
    surface = tools.instance_tools({}, registry=None)
    assert {tool.name for tool in surface} == {"read", "tool_search", "tool_load", "skill_search", "skill_load"}


def test_reviewer_returns_unverifiable_without_numeric_evidence():
    from finance_multiagent.application.research.agent_tools import compare_value
    assert compare_value({"amount": "12.50"}, ["amount"], "12.5") == "matched"
    assert compare_value({"amount": "12.50"}, ["amount"], "12.6") == "mismatch"
    assert compare_value({"amount": 12.5}, ["amount"], "12.5") == "unverifiable"
    assert compare_value({}, ["amount"], "12.5") == "unverifiable"

