from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml

from finance_multiagent.core.domain import DomainError
from finance_multiagent.core.ids import encode_id
from finance_multiagent.runtime.planning import plans
from finance_multiagent.execution.skills import PACK_ROOT

SNAPSHOT = yaml.safe_load(
    (PACK_ROOT / "report_comment" / "workflow.yaml").read_text(encoding="utf-8")
)


def fake_entry(_session, plan, spec):
    return SimpleNamespace(
        id=uuid4(), workspace_id=plan.workspace_id, plan_id=plan.id,
        task_key=spec["task_key"], kind=spec.get("kind"), profile=spec.get("profile"),
        status="PENDING", current_task_run_id=None, attempts=0, brief={}, revision_count=0,
        waiting_reason=None, updated_at=None, outputs_spec=spec.get("outputs_spec", {}),
        input_bindings=spec.get("input_bindings", {}), workflow_tool_versions=None,
    )


def draft_row(status, *, run=True):
    return SimpleNamespace(
        id=uuid4(), task_key="draft", kind="agent", profile="leader", status=status,
        current_task_run_id=uuid4() if run else None, attempts=2, revision_count=0,
        brief={}, waiting_reason=None, updated_at=None, outputs_spec={"report": "json"},
        input_bindings={}, workflow_tool_versions=None,
    )


@pytest.fixture
def append_env(monkeypatch):
    draft = draft_row("SUCCEEDED")
    plan = SimpleNamespace(
        id=uuid4(), workspace_id=uuid4(), source="workflow", status="running",
        waiting_reason=None, pause_requested=False, plan_version=1,
        activated_optional_task_keys=[], template_snapshot=SNAPSHOT,
        template_bundle_ref=None, completion_verdict={"met": False}, ended_at=None,
    )
    session = Mock()
    session.scalars.return_value = []
    monkeypatch.setattr(plans, "task_rows", lambda *_: [draft])
    monkeypatch.setattr(plans, "edges", lambda *_: [])
    monkeypatch.setattr(plans, "entry_task", fake_entry)
    monkeypatch.setattr(plans, "event", Mock())
    return session, plan, draft


def test_append_rejects_approval_waiting_without_mutation(append_env):
    session, plan, _draft = append_env
    plan.status, plan.waiting_reason = "waiting", "approval"
    plan.activated_optional_task_keys = ["macro_memo"]
    with pytest.raises(DomainError, match="审批等待中不可追加研究"):
        plans.append_research(session, plan, {"tasks": [{"task_key": "valuation"}]})
    assert plan.activated_optional_task_keys == ["macro_memo"]
    session.add.assert_not_called()


def test_append_resets_succeeded_downstream_and_resumes_waiting_plan(append_env):
    session, plan, draft = append_env
    plan.status, plan.waiting_reason = "waiting", "completion_unsatisfied"
    run = SimpleNamespace(status="succeeded", superseded_at=None, ended_at=None)
    session.get.side_effect = lambda model, ident: run if ident == draft.current_task_run_id else None
    result = plans.append_research(session, plan, {"tasks": [{"task_key": "valuation"}]})
    assert plan.status == "running" and plan.waiting_reason is None
    assert plan.completion_verdict is None
    assert plan.activated_optional_task_keys == ["valuation"]
    assert draft.status == "PENDING" and draft.current_task_run_id is None and draft.attempts == 0
    assert run.superseded_at is not None
    assert encode_id("tk", draft.id) in result["invalidated_task_ids"]


def test_append_rejects_running_consumer(append_env):
    session, plan, draft = append_env
    draft.status = "RUNNING"
    with pytest.raises(DomainError, match="消费节点已经开始"):
        plans.append_research(session, plan, {"tasks": [{"task_key": "valuation"}]})
    assert plan.activated_optional_task_keys == []
    session.add.assert_not_called()


def test_append_planned_plan_stays_planned(append_env):
    session, plan, draft = append_env
    plan.status, draft.status = "planned", "PENDING"
    result = plans.append_research(session, plan, {"tasks": [{"task_key": "valuation"}]})
    assert plan.status == "planned"
    assert plan.activated_optional_task_keys == ["valuation"]
    assert result["status"] == "planned"


def test_append_validation_failure_does_not_activate_keys(append_env):
    session, plan, _draft = append_env
    with pytest.raises(DomainError, match="模板没有声明"):
        plans.append_research(session, plan, {"tasks": [{"task_key": "unknown_optional"}]})
    assert plan.activated_optional_task_keys == []
    session.add.assert_not_called()