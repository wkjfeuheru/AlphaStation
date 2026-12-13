from pathlib import Path
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4
from zipfile import ZipFile

import pytest

from finance_multiagent.application.operations import approvals as approval_api
from finance_multiagent.application.delivery.artifact_views import report_fields
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research import task_worker as plan_executor
from finance_multiagent.application.research import plans
from finance_multiagent.application.delivery.reports import workflow as report_workflow
from finance_multiagent.application.delivery.reports import reports


@pytest.fixture
def waiting_report(monkeypatch):
    fetch, draft, gate = [
        SimpleNamespace(
            id=uuid4(), task_key=key, status="WAITING" if key == "qc" else "SUCCEEDED",
            attempts=2, revision_count=0, waiting_reason="needs_attention" if key == "qc" else None,
            current_task_run_id=uuid4(), kind="gate" if key == "qc" else "agent",
            profile="leader", brief={},
        )
        for key in ("fetch", "draft", "qc")
    ]
    report = SimpleNamespace(
        id=uuid4(), source="workflow", status="waiting", waiting_reason="needs_attention",
        plan_version=1, inputs={"ticker": "DEMO_A", "as_of": "2026-11-20"},
    )
    monkeypatch.setattr(plans, "task_rows", lambda *_: [fetch, draft, gate])
    monkeypatch.setattr(plans, "edges", lambda *_: [
        SimpleNamespace(from_task_id=fetch.id, to_task_id=draft.id),
        SimpleNamespace(from_task_id=draft.id, to_task_id=gate.id),
    ])
    monkeypatch.setattr(plans, "event", Mock())
    return MagicMock(), report, fetch, draft, gate


def test_report_revision_restarts_fetch_after_input_change(waiting_report):
    session, report, fetch, draft, gate = waiting_report
    result = plans.revise(session, report, draft, {
        "feedback": "调整标的和时点",
        "inputs_patch": {"ticker": "DEMO_B", "as_of": "2026-10-02"},
    })
    assert report.inputs == {"ticker": "DEMO_B", "as_of": "2026-10-02"}
    assert len(result["invalidated_task_ids"]) == 3
    assert draft.status == "READY"
    assert all(t.status == "PENDING" and not t.current_task_run_id and t.attempts == 0
               for t in (fetch, gate))


def test_report_revision_preserves_fetch_for_feedback_only(waiting_report):
    session, report, fetch, draft, gate = waiting_report
    run = fetch.current_task_run_id
    plans.revise(session, report, draft, {"feedback": "精简措辞"})
    assert fetch.current_task_run_id == run and fetch.status == "SUCCEEDED"
    assert draft.status == "READY" and gate.status == "PENDING"


def test_report_revision_requires_completed_target(waiting_report):
    session, report, fetch, draft, _gate = waiting_report
    draft.status = "WAITING"
    with pytest.raises(DomainError, match="仅已完成任务可修订"):
        plans.revise(session, report, draft, {"feedback": "修改"})


def test_report_revision_rejects_target_outside_blocking_upstream(waiting_report, monkeypatch):
    session, report, fetch, draft, gate = waiting_report
    other = SimpleNamespace(
        id=uuid4(), task_key="other", status="SUCCEEDED", attempts=0, revision_count=0,
        current_task_run_id=uuid4(), kind="agent", profile="leader", brief={},
    )
    monkeypatch.setattr(plans, "task_rows", lambda *_: [fetch, draft, gate, other])
    with pytest.raises(DomainError, match="不在阻断节点上游"):
        plans.revise(session, report, other, {"feedback": "修改"})


def test_report_revision_does_not_resurrect_cancelled_tasks(waiting_report, monkeypatch):
    session, report, fetch, draft, gate = waiting_report
    cancelled = SimpleNamespace(
        id=uuid4(), task_key="cancelled", status="CANCELLED", attempts=1, revision_count=0,
        current_task_run_id=None, kind="agent", profile="leader", brief={},
    )
    monkeypatch.setattr(plans, "task_rows", lambda *_: [fetch, draft, gate, cancelled])
    monkeypatch.setattr(plans, "edges", lambda *_: [
        SimpleNamespace(from_task_id=fetch.id, to_task_id=draft.id),
        SimpleNamespace(from_task_id=draft.id, to_task_id=gate.id),
        SimpleNamespace(from_task_id=draft.id, to_task_id=cancelled.id),
    ])
    plans.revise(session, report, draft, {"feedback": "修改"})
    assert cancelled.status == "CANCELLED"


def test_report_revision_requires_a_blocking_node(waiting_report, monkeypatch):
    session, report, fetch, draft, gate = waiting_report
    gate.status = "SUCCEEDED"
    with pytest.raises(DomainError, match="没有可定位的阻断节点"):
        plans.revise(session, report, draft, {"feedback": "修改"})


@pytest.mark.parametrize("patch", [None, [], "ticker", {"ticker": []}, {"as_of": "invalid"}])
def test_report_revision_rejects_invalid_patch_without_changes(waiting_report, patch):
    session, report, fetch, draft, _gate = waiting_report
    original_run = draft.current_task_run_id
    with pytest.raises(DomainError):
        plans.revise(session, report, draft, {"feedback": "修改", "inputs_patch": patch})
    assert report.plan_version == 1 and draft.current_task_run_id == original_run
    assert fetch.status == "SUCCEEDED"


def test_qualitative_claim_requires_its_own_frozen_reference():
    fact = {"fact_id": "sales", "metric": "operating_income", "unit": "元",
            "value": "12", "request_id": "req_income"}
    body = "## 公司概况\n公司是行业唯一供应商。\n- 营业收入：{{fact:sales}}"
    with pytest.raises(DomainError, match="引用"):
        reports.compile_report(body, [fact], evidence=[])
    cited = body.replace("供应商。", "供应商。{{cite:req_doc}}")
    result = reports.compile_report(cited, [fact], evidence=[{"request_id": "req_doc"}])
    assert result["qualitative_claims"] == [
        {"section": "公司概况", "text": "公司是行业唯一供应商。", "evidence_refs": ["req_doc"]},
    ]
    assert "{{cite:" not in result["markdown"]
    with pytest.raises(DomainError):
        reports.compile_report(cited.replace("req_doc", "req_other"), [fact], evidence=[{"request_id": "req_doc"}])
    with pytest.raises(DomainError):
        reports.compile_report(cited.replace("供应商。", "供应商。具备垄断地位。"), [fact], evidence=[{"request_id": "req_doc"}])


def test_report_render_includes_native_word_format(tmp_path):
    from docx import Document

    template = Path("src/finance_multiagent/agents/skills/report_comment/templates/comment_report.docx")
    path = tmp_path / "result.docx"
    report = SimpleNamespace(title="测试", inputs={"ticker": "600519.SH", "as_of": "2026-11-29"})
    reports.render_docx(template.read_bytes(), report,
                       "## 财务分析\n正文有 **关键数据**。\n- 列表\n\n|指标|值|\n|---|---|\n|收入|较高|", path)
    document = Document(path)
    assert any(p.text == "财务分析" and p.style.name.startswith("Heading") for p in document.paragraphs)
    assert any(r.bold is True and r.text == "关键数据" for p in document.paragraphs for r in p.runs)
    assert any(p.text == "列表" and p.style.name == "List Bullet" for p in document.paragraphs)
    assert any(table.cell(0, 0).text == "指标" and table.cell(1, 1).text == "较高" for table in document.tables)


def test_review_rejects_missing_locator_and_evidence():
    sub = {"draft": {"artifact_id": "art_test", "version": 1, "content_hash": "sha256:test"}}
    finding = {"finding_id": "gap", "aspect": "fact", "severity": "high",
               "reason": "缺少报告数据", "suggested_action": "补充后重新提交"}
    with pytest.raises(DomainError, match="证据"):
        report_workflow.check_review({"status": "request_revision", "findings": [finding]}, sub)
    finding.update(target_section="财务分析", evidence_refs=["art_test"])
    checked = report_workflow.check_review({"status": "request_revision", "findings": [finding]}, sub)
    assert checked["findings"] == [finding]


def test_approval_assigns_eligible_user_in_account_mode(monkeypatch):
    from finance_multiagent.application.accounts import auth

    session = Mock()
    owner = SimpleNamespace(id=uuid4(), status="active", role="member")
    session.get.return_value = owner
    approver = uuid4()
    session.scalar.return_value = approver
    monkeypatch.setattr(auth, "account_mode", lambda: True)
    assert report_workflow.default_assignee(session, owner.id) == approver
    owner.role = "approver"
    assert report_workflow.default_assignee(session, owner.id) == owner.id
    owner.status = "disabled"
    session.scalar.return_value = None
    assert report_workflow.default_assignee(session, owner.id) is None


def test_legacy_report_metadata_from_frozen_draft(monkeypatch):
    from finance_multiagent.shared.ids import encode_id

    draft = SimpleNamespace(id=uuid4())
    session = Mock()
    session.get.return_value = draft
    monkeypatch.setattr(report_workflow, "read_artifact", lambda _: (
        "## 财务分析\n研究时点不同。\n\n研究标的：DEMO_A　研究时点：2026-11-20\n"
    ).encode())
    plan = SimpleNamespace(title="报告", inputs={"ticker": "DEMO_B", "as_of": "2026-10-02"})
    assert report_workflow.report_metadata(session, plan, {"draft": {"artifact_id": encode_id("art", draft.id)}}) == {
        "title": "报告", "ticker": "DEMO_A", "as_of": "2026-11-20",
    }


def test_pending_approval_brief_preserves_actual_data():
    from finance_multiagent.application.operations.approval_views import brief
    from finance_multiagent.shared.ids import encode_id
    from finance_multiagent.shared.clock import now

    approval = SimpleNamespace(
        id=uuid4(), plan_id=uuid4(), task_id=uuid4(), artifact_id=uuid4(),
        artifact_version=2, status="pending", due_at=None, created_at=now(),
    )
    payload = brief(approval, "abc")
    assert payload["id"] == encode_id("apr", approval.id)
    assert payload["status"] == "pending" and payload["artifact_version"] == 2


def test_approval_sla_reads_env(monkeypatch):
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 11, 29, tzinfo=timezone.utc)
    monkeypatch.delenv("FMA_APPROVAL_SLA_HOURS", raising=False)
    assert report_workflow.approval_due_at(base) == base + timedelta(hours=24)
    monkeypatch.setenv("FMA_APPROVAL_SLA_HOURS", "1.5")
    assert report_workflow.approval_due_at(base) == base + timedelta(hours=1.5)
    monkeypatch.setenv("FMA_APPROVAL_SLA_HOURS", "0")
    assert report_workflow.approval_due_at(base) is None
    monkeypatch.setenv("FMA_APPROVAL_SLA_HOURS", "bad")
    with pytest.raises(DomainError, match="SLA"):
        report_workflow.approval_due_at(base)


def test_repair_filter_is_scoped_to_visible_workspace_or_assignee(monkeypatch):
    from sqlalchemy import select

    from finance_multiagent.application.operations import approvals as approval_api
    from finance_multiagent.infrastructure.persistence.models.approvals import Approval

    monkeypatch.setattr(approval_api, "account_mode", lambda: False)
    user = SimpleNamespace(id=uuid4(), role="member", status="active")
    sql = str(select(Approval.id).where(approval_api.needs_repair(user)))
    assert "workspaces.owner_id" in sql
    assert "approvals.assignee_id" in sql
    monkeypatch.setattr(approval_api, "account_mode", lambda: True)
    monkeypatch.setattr(approval_api, "eligible_approver", lambda _: True)
    account_sql = str(select(Approval.id).where(approval_api.needs_repair(user)))
    assert "users.id" in account_sql and "approvals.assignee_id IS NULL" in account_sql


def test_reject_does_not_enqueue_resume(monkeypatch):
    from finance_multiagent.application.operations import approvals as approval_api
    from finance_multiagent.infrastructure.events import outbox
    from finance_multiagent.application.delivery.reports.reports import QUALITATIVE_SCHEMA

    user = SimpleNamespace(id=uuid4(), role="approver", status="active")
    approval = SimpleNamespace(
        id=uuid4(), plan_id=uuid4(), task_id=uuid4(), task_run_id=uuid4(),
        artifact_id=uuid4(), artifact_version=1, status="pending", assignee_id=user.id,
        workspace_id=uuid4(), decision=None, comment=None, decided_by=None,
        decided_at=None, updated_at=None,
    )
    plan = SimpleNamespace(id=approval.plan_id, status="waiting", waiting_reason="approval")
    run = SimpleNamespace(
        id=approval.task_run_id, status="waiting", output_ports=None,
        resolved_inputs={"ports": {
            "submitted": {"draft": {"artifact_id": "art_draft", "version": 1, "content_hash": "sha256:x"}},
            "qc_verdict": {"qualitative_schema": QUALITATIVE_SCHEMA},
        }},
    )
    task = SimpleNamespace(
        id=approval.task_id, status="WAITING", current_task_run_id=run.id,
        waiting_reason="approval",
    )
    session = Mock()
    session.get.side_effect = lambda model, ident: task if ident == task.id else run
    enqueued = []
    monkeypatch.setattr(approval_api, "find", lambda *_: (plan, approval))
    monkeypatch.setattr(approval_api, "current_user", lambda _: user)
    monkeypatch.setattr(approval_api, "eligible_approver", lambda _: True)
    monkeypatch.setattr(approval_api, "pending", lambda *_: None)
    monkeypatch.setattr(approval_api, "verify_pair", lambda *_: (SimpleNamespace(id=approval.artifact_id, version=1), {}))
    monkeypatch.setattr(approval_api, "view", lambda *_: {})
    monkeypatch.setattr(approval_api, "audit", lambda *_: None)
    monkeypatch.setattr(approval_api.plans, "event", lambda *_: None)
    monkeypatch.setattr(outbox, "enqueue", lambda *args, **kwargs: enqueued.append(args))
    result = approval_api.decide("apr_x", {"decision": "reject", "comment": "补充材料"}, Mock(), session)
    assert result["resume"] is None and enqueued == []
    assert plan.waiting_reason == task.waiting_reason == "needs_attention"
    assert approval.status == "rejected"


def test_approval_view_degrades_when_related_rows_are_missing():
    approval = SimpleNamespace(
        id=uuid4(), plan_id=uuid4(), task_id=uuid4(), task_run_id=uuid4(),
        artifact_id=uuid4(), artifact_version=1, status="pending", due_at=None,
        created_at=None, workspace_id=uuid4(), gate_summary=[], summary=None,
        risk=None, question=None, comment=None, decision=None, assignee_id=None,
        decided_by=None, updated_at=None, decided_at=None, superseded_by=None,
    )
    session = Mock()
    session.get.return_value = None
    result = approval_api.view(session, approval)
    assert result["artifact_content_hash"] is None
    assert result["title"] is None and result["ticker"] is None
    assert result["review_verdict"] is None


def test_report_fields_rejects_missing_run_without_crashing():
    row = SimpleNamespace(
        kind="draft", task_run_id=uuid4(), plan_id=uuid4(), is_current=True,
    )
    session = Mock()
    session.get.return_value = None
    assert report_fields(session, row) == {"exportable": False}


def test_settle_treats_missing_evaluator_verdict_as_unsatisfied(monkeypatch):
    plan = SimpleNamespace(
        id=uuid4(), source="workflow", status="running", waiting_reason=None,
        ended_at=None, pause_requested=False, evaluator_task_id=uuid4(),
        completion_policy={"on_unsatisfied": "wait"}, completion_verdict=None,
    )
    task = SimpleNamespace(id=uuid4(), status="SUCCEEDED", task_key="draft", waiting_reason=None)
    monkeypatch.setattr(plan_executor.plans, "event", Mock())
    plan_executor.settle(Mock(), plan, [task])
    assert plan.status == "waiting"
    assert plan.waiting_reason == "completion_unsatisfied"
    assert plan.completion_verdict is None


class _CachedObject:
    def __init__(self, raw):
        self.raw = raw

    def read(self):
        return self.raw

    def close(self):
        pass

    def release_conn(self):
        pass


class _CacheStore:
    def __init__(self, raw):
        self.raw = raw
        self.removed = []

    def get_object(self, _bucket, _key):
        return _CachedObject(self.raw)

    def remove_object(self, bucket, key):
        self.removed.append((bucket, key))


def _zip_bytes(files):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as pack:
        for name, raw in files.items():
            pack.writestr(name, raw)
    return buffer.getvalue()


def test_render_cache_reads_complete_archive():
    files = {name: name.encode() for name in reports.FINAL}
    store = _CacheStore(_zip_bytes(files))
    assert report_workflow._cached_render(store, "bucket", "key") == files
    assert store.removed == []


def test_render_cache_removes_corrupt_archive():
    store = _CacheStore(b"not-a-zip")
    assert report_workflow._cached_render(store, "bucket", "key") is None
    assert store.removed == [("bucket", "key")]


def test_render_cache_removes_archive_missing_final_member():
    store = _CacheStore(_zip_bytes({next(iter(reports.FINAL)): b"only-one"}))
    assert report_workflow._cached_render(store, "bucket", "key") is None
    assert store.removed == [("bucket", "key")]
