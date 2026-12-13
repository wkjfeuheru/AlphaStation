from types import SimpleNamespace


def test_main_and_child_capabilities_are_separate_and_do_not_expand_grants():
    from finance_multiagent.application.runtime import main_profile
    from finance_multiagent.agents.profiles import child_profile
    main = main_profile()
    assert main.planning == "global" and main.delegate and not main.ptc
    child = child_profile(main, role="financial_analyst", tools={"read", "execute_code"})
    assert child.planning == "local" and not child.delegate and child.ptc
    assert child.tools == frozenset({"read", "execute_code"})
    assert child.depth == 1 and main.depth == 0


def test_legacy_fields_are_only_translated_at_application_boundary():
    from finance_multiagent.application.compat.profiles import profile_for_plan
    plan = SimpleNamespace(root_spec={}, execution_mode="direct", orchestration={"constraints": {}})
    assert not profile_for_plan(plan).delegate
    plan.execution_mode = "hybrid"
    assert profile_for_plan(plan).delegate and profile_for_plan(plan).ptc
    plan.orchestration["constraints"] = {"no_code": True}
    assert not profile_for_plan(plan).ptc


def test_persisted_profile_takes_precedence_over_legacy_display_mode():
    from finance_multiagent.application.runtime import main_profile
    from finance_multiagent.application.compat.profiles import profile_for_plan
    plan = SimpleNamespace(root_spec={"harness_profile": main_profile().to_dict()},
                           execution_mode="direct", orchestration={"constraints": {}})
    assert profile_for_plan(plan).delegate


def test_child_configuration_rejects_recursive_delegation():
    import pytest
    from finance_multiagent.agents.profiles import AgentProfile
    with pytest.raises(ValueError, match="subagents"):
        AgentProfile(role="child", depth=1, planning="local", delegate=True, ptc=False)


def test_direct_and_ptc_preferences_do_not_remove_planning_or_delegate():
    from finance_multiagent.application.research.routing import route
    for execution in ("direct", "ptc"):
        result = route("解释ROE", classify=None, capabilities={"direct", "planning", "ptc", "hybrid"},
                       tool_execution=execution)
        assert result.status == "selected"
        profile = result.capabilities["profile"]
        assert profile["planning"] == "global" and profile["delegate"]
        assert profile["ptc"] == profile["child_ptc"] == (execution == "ptc")


def test_disabled_capabilities_are_removed_even_from_supplied_tool_source():
    from finance_multiagent.harness.factory import build_engine
    from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
    from finance_multiagent.application.runtime import main_profile
    profile = main_profile().model_copy(update={"delegate": False, "planning": "off", "skills": False, "memory": "off"})
    supplied = [ToolCall(name, name, {}, lambda _: None) for name in
                ["read", "write_todos", "agent_dispatch", "agent_wait", "skill_load", "skill_search", "memory_search"]]
    engine = build_engine(model=None, tools=supplied, gateway=None, checkpoints=None, prompt="", profile=profile)
    names = {item.name for item in engine.middleware}
    assert not names.intersection({"planning", "subagent", "skills", "memory"})
    catalog = next(item for item in engine.middleware if item.name == "tool_catalog")
    assert set(catalog.catalog.entries()) == {"read"}


def test_tool_alias_retains_receipt_owner_and_canonical_permission_name():
    from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
    from finance_multiagent.harness.tools.catalog import ToolCatalog
    original = ToolCall("financial::statement", "read financials", {}, lambda _: None, receipt_policy="backend")
    alias = ToolCatalog.alias("financial__statement", original)
    assert alias.receipt_policy == "backend" and alias.qualified_name == original.name
