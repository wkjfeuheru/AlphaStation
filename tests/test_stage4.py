import pytest

from finance_multiagent.core.domain import DomainError


def test_stage4_routes():
    from finance_multiagent.main import app

    paths = app.openapi()["paths"]
    for path in ["/plans", "/tasks/{task_id}", "/skills", "/plans/{plan_id}/events"]:
        assert "/api/v1" + path in paths


def test_graph_rejects_cycle_and_non_dependency_output():
    from finance_multiagent.runtime.tasks.task_graph import validate_graph

    base = {"kind": "agent", "profile": "leader", "outputs_spec": {"summary": "text"}}
    a, b = dict(base, task_key="a"), dict(base, task_key="b", deps=["a"])
    validate_graph([a, b])
    with pytest.raises(DomainError):
        validate_graph([dict(a, deps=["b"]), b])
    with pytest.raises(DomainError):
        validate_graph(
            [
                a,
                dict(
                    b,
                    deps=[],
                    input_bindings={"facts": {"kind": "task_output", "task_key": "a", "port": "summary"}},
                ),
            ]
        )


def test_missing_capabilities_checked_after_deny_and_profile():
    from finance_multiagent.runtime.tasks.task_graph import effective_tools
    from finance_multiagent.data.surface import classify_tool

    tools = [classify_tool("fuyao", "get_income"), classify_tool("financekb", "search_research")]
    grant = {"capabilities": ["data.financial", "data.disclosure"], "deny": ["financekb::*"]}
    with pytest.raises(DomainError) as caught:
        effective_tools("data-research", grant, tools, ["data.financial", "data.disclosure"])
    assert caught.value.details["missing_capabilities"] == ["data.disclosure"]


def test_attempt_can_only_finish_while_current_and_leased():
    from datetime import timedelta
    from types import SimpleNamespace as Row
    from finance_multiagent.core.clock import now
    from finance_multiagent.runtime.planning.plan_executor import active

    plan, task = Row(status="running"), Row(status="RUNNING", current_task_run_id="new")
    run = Row(id="new", status="running", lease_expires_at=now() + timedelta(seconds=30))
    assert active(plan, task, run)
    plan.status = "cancelled"
    assert not active(plan, task, run)
    plan.status, run.id = "running", "old"
    assert not active(plan, task, run)
    run.id, run.lease_expires_at = "new", now() - timedelta(seconds=1)
    assert not active(plan, task, run)


def test_input_identity_binds_graph_version_ports_and_skill():
    from types import SimpleNamespace as Row
    from finance_multiagent.runtime.planning.plan_executor import input_identity

    plan = Row(id="p", plan_version=1, inputs={}, template_snapshot_hash=None)
    task = Row(task_key="extract", skill_binding=None, tool_grant={})
    original = input_identity(plan, task, {"price": 1})
    assert original != input_identity(plan, task, {"price": 2})
    plan.plan_version += 1
    assert original != input_identity(plan, task, {"price": 1})


def test_artifact_versions_route():
    from finance_multiagent.main import app

    assert "/api/v1/artifacts/{artifact_id}/versions" in app.openapi()["paths"]
