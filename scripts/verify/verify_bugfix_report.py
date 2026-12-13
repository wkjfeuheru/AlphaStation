"""Verify report fixes on an isolated account-mode Compose project.

Pipe this file to python in the isolated API container. The database changes
are rolled back and the generated files remain in that project's MinIO volume.
"""

import hashlib
from datetime import datetime, timezone
from io import BytesIO
import json
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
from zipfile import ZipFile

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_multiagent.application.api import approvals
from finance_multiagent.application.api import planning
from finance_multiagent.application.accounts.service import create_user
from finance_multiagent.application.sources.normalize import normalize_invocation
from finance_multiagent.application.sources.service import _insert_provenance
from finance_multiagent.application.sources.service import read_provenance_result
from finance_multiagent.infrastructure.persistence.models.approvals import Approval
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import plans
from finance_multiagent.application.delivery.reports import evidence as report_evidence
from finance_multiagent.application.delivery.reports import workflow as report_workflow
from finance_multiagent.application.delivery.reports import writer as report_writer
from finance_multiagent.application.delivery.reports import reports
from finance_multiagent.application.workspaces import service as workspaces
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
from finance_multiagent.application.accounts.auth import account_mode
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.shared.clock import now
from finance_multiagent.application.delivery.artifacts import write_artifact


REQUEST = SimpleNamespace(state=SimpleNamespace(request_id="report-bugfix-qa"))


def denied(code, call, *args):
    try:
        call(*args)
    except DomainError as error:
        assert error.code == code, (code, error.code)
    else:
        raise AssertionError(f"expected {code} from {call.__name__}")


def run_row(db, plan, task, ports):
    attempt = db.scalar(select(func.max(TaskRun.attempt)).where(TaskRun.task_id == task.id)) or 0
    stamp = now()
    run = TaskRun(
        id=new_uuid(), workspace_id=plan.workspace_id, task_id=task.id, attempt=attempt + 1,
        status="running", resolved_inputs={"ports": ports, "upstream_runs": {}},
        input_fingerprint="a" * 64, started_at=stamp, created_at=stamp,
    )
    db.add(run)
    task.current_task_run_id, task.status = run.id, "RUNNING"
    task.attempts += 1
    db.flush()
    return run


def succeed(task, run, ports):
    run.output_ports, run.status, run.ended_at = ports, "succeeded", now()
    task.status, task.ended_at = "SUCCEEDED", run.ended_at


def finish_internal(db, plan, task, ports, rendered=None):
    run = run_row(db, plan, task, ports)
    outputs = report_workflow.run_internal(db, plan, task, run, rendered)
    succeed(task, run, outputs)
    return outputs


def fixture_model(**kwargs):
    sections = kwargs["output_schema"]["properties"]
    answer = {}
    for section, spec in sections.items():
        props = spec["properties"]
        allowed = props["indicators"]["items"]["enum"]
        answer[section] = {
            "body": props["body"]["enum"][-1],
            "indicators": allowed[:1] if props["indicators"]["minItems"] else [],
        }
    return json.dumps(answer, ensure_ascii=False), {"prompt_tokens": 0, "completion_tokens": 0}, None


def freeze_draft(db, plan, task, *, invalid_claim=False):
    fetch_run = run_row(db, plan, task["fetch"], {})
    ticker = plan.inputs["ticker"]
    stamp = int(datetime(2025, 8, 1, tzinfo=timezone.utc).timestamp() * 1000)
    raw = {"data": {"item": [{
        "ticker": ticker.split(".")[0], "currency": "CNY", "report_date_ms": stamp, "period_end_ms": stamp,
        "fiscal_period": "FY", "operating_income": 12, "operating_profit": 3,
    }]}}
    response = normalize_invocation(
        server_id="fuyao", original_name="get_a_share_financials_income_statements",
        params={"thscode": ticker}, raw=raw, endpoint="https://fixture.invalid",
    )
    prv, _ = _insert_provenance(
        db, response, SimpleNamespace(name="fuyao"), plan.workspace_id, None, plan.id, fetch_run.id, "data-research",
    )
    row = db.get(ProvenanceRecord, decode_id("prv", prv))
    facts, evidence = report_evidence.evidence_record(
        row, ticker, plan.inputs["as_of"], raw_result=read_provenance_result(db, row),
    )
    assert facts and all(f["ticker"] == ticker for f in facts)
    fetch_ports = {
        name: write_artifact(db, plan, task["fetch"], fetch_run, name, value)
        for name, value in {"facts": facts, "evidence": [evidence]}.items()
    }
    succeed(task["fetch"], fetch_run, fetch_ports)
    analysis = run_row(db, plan, task["fin_analyze"], fetch_ports)
    computed = write_artifact(db, plan, task["fin_analyze"], analysis, "facts", [])
    succeed(task["fin_analyze"], analysis, {"facts": computed})
    author_run = run_row(db, plan, task["draft"], {})
    with patch.object(report_writer, "run_agent", fixture_model):
        answer, _, _ = report_writer.author(
            plan, task["draft"], author_run, {"source_facts": facts, "evidence": [evidence]},
            lambda: False, "测试",
        )
    md = json.loads(answer)["report"]
    if invalid_claim:
        md = md.replace("## 公司概况", "## 公司概况\n公司是行业唯一供应商。")
    draft_ref = write_artifact(db, plan, task["draft"], author_run, "report", md)
    succeed(task["draft"], author_run, {"report": draft_ref})
    return {"source_facts": fetch_ports["facts"], "evidence": fetch_ports["evidence"],
            "computed_facts": computed, "draft_md": draft_ref}


def make_approval(db, plan, task, inputs):
    sub = finish_internal(db, plan, task["submit_report"], inputs)["submitted"]
    qc = finish_internal(db, plan, task["qc"], {"submitted": sub})["qc_verdict"]
    assert qc["passed"] and qc["qualitative_schema"] == reports.QUALITATIVE_SCHEMA, qc
    ports = {"submitted": sub, "qc_verdict": qc}
    run = run_row(db, plan, task["approval"], ports)
    report_workflow.run_internal(db, plan, task["approval"], run, None)
    run.status = "waiting"
    task["approval"].status, task["approval"].waiting_reason = "WAITING", "approval"
    plan.status, plan.waiting_reason = "waiting", "approval"
    db.flush()
    return sub, approvals.approvals(plan_id=encode_id("pl", plan.id), status="pending", s=db)["items"][0]


def verify(db):
    suffix = uuid4().hex[:10]
    owner = create_user(db, f"report-owner-{suffix}@qa.invalid", "普通研究员", token_urlsafe(24), "member")
    reviewer = create_user(db, f"report-approver-{suffix}@qa.invalid", "验收审批人", token_urlsafe(24), "approver")
    # Existing restored approvers use UUIDv7. Ensure this fixture is selected by stable ID order.
    reviewer.id = UUID(int=int(suffix, 16))
    actor_id.set(owner.id)
    workspace = workspaces.create_workspace(db, {"name": f"报告修复验收 {suffix}"}, "report-bugfix-qa")
    plan = plans.create(db, {
        "workspace_id": workspace["id"], "source": "workflow", "template": "report_comment",
        "mode_rationale": "验证报告修复", "inputs": {"ticker": "600519.SH", "as_of": "2026-11-20"},
    })
    plan_id = encode_id("pl", plan.id)
    task = {row.task_key: row for row in plans.task_rows(db, plan)}

    bad = freeze_draft(db, plan, task, invalid_claim=True)
    submit_run = run_row(db, plan, task["submit_report"], bad)
    denied("submit_blocked", report_workflow.run_internal, db, plan, task["submit_report"], submit_run, None)
    good = bad.copy()
    row = db.get(Artifact, decode_id("art", bad["draft_md"]["artifact_id"]))
    md = json.loads(read_artifact(row)).replace("公司是行业唯一供应商。\n", "")
    author_run = db.get(TaskRun, task["draft"].current_task_run_id)
    good["draft_md"] = write_artifact(db, plan, task["draft"], author_run, "report", md)
    author_run.output_ports = {"report": good["draft_md"]}
    submit_run.status, submit_run.ended_at = "failed", now()

    first, original = make_approval(db, plan, task, good)
    assert original["assignee"]["id"] == encode_id("us", reviewer.id)
    view = planning.plan_view(db, plan, detail=True)
    assert view["pending_approvals"][0]["id"] == original["id"]
    db.get(Approval, decode_id("apr", original["id"])).assignee_id = owner.id
    db.flush()
    actor_id.set(reviewer.id)
    repaired = approvals.approvals(status="pending", assignee="me", s=db)["items"]
    assert original["id"] in {item["id"] for item in repaired}
    actor_id.set(owner.id)
    denied("forbidden", approvals.decide, original["id"], {"decision": "approve", "comment": "越权"},
           REQUEST, db)

    artifact_id = first["draft"]["artifact_id"]
    finding = {"finding_id": "missing", "aspect": "fact", "severity": "high",
               "reason": "缺证据", "suggested_action": "补充证据"}
    denied("review_verdict_invalid", report_workflow.validate_review, db, plan, first,
           {"status": "request_revision", "findings": [finding]})
    finding.update(target_section="财务分析", evidence_refs=["req_unbound"])
    denied("review_verdict_invalid", report_workflow.validate_review, db, plan, first,
           {"status": "request_revision", "findings": [finding]})
    finding["evidence_refs"] = [artifact_id]
    assert report_workflow.validate_review(db, plan, first, {
        "status": "request_revision", "findings": [finding],
    })["artifact_id"] == artifact_id

    actor_id.set(reviewer.id)
    approvals.decide(original["id"], {"decision": "reject", "comment": "核对另一标的"}, REQUEST, db)
    actor_id.set(owner.id)
    denied("invalid_argument", plans.revise, db, plan, task["draft"], {"feedback": "修订", "inputs_patch": []})
    original_fetch = task["fetch"].current_task_run_id
    plans.revise(db, plan, task["draft"], {
        "feedback": "换标的和研究日期", "inputs_patch": {"ticker": "000001.SZ", "as_of": "2026-11-23"},
    })
    assert task["fetch"].current_task_run_id is None and task["fetch"].attempts == 0
    historical = planning.artifact(artifact_id, db)
    assert (historical["ticker"], historical["as_of"], historical["is_current"]) == (
        "600519.SH", "2026-11-20", False,
    )

    second, approved = make_approval(db, plan, task, freeze_draft(db, plan, task))
    new_fetch = task["fetch"].current_task_run_id
    assert new_fetch != original_fetch and db.get(TaskRun, new_fetch).attempt == 2
    assert second["draft"]["version"] == first["draft"]["version"] + 1
    assert second["metadata"]["ticker"] == "000001.SZ"
    actor_id.set(reviewer.id)
    approvals.decide(approved["id"], {"decision": "approve", "comment": "确认新版证据"}, REQUEST, db)
    refs = {"submitted": second, **db.get(TaskRun, task["approval"].current_task_run_id).output_ports}
    rendered = report_workflow.prepare_render(db, plan, refs)
    final = finish_internal(db, plan, task["render"], refs, rendered)
    assert set(final) == set(reports.FINAL)
    assert all(hashlib.sha256(rendered[name]).hexdigest() == ref["content_hash"].removeprefix("sha256:")
               for name, ref in final.items())
    assert rendered["final_pdf"].startswith(b"%PDF-")
    with ZipFile(BytesIO(rendered["final_docx"])) as docx:
        xml = docx.read("word/document.xml")
        assert b"ListBullet" in xml and "财务分析".encode() in xml
    actor_id.set(owner.id)
    assert planning.artifact(second["draft"]["artifact_id"], db)["exportable"]
    chain = approvals.chain(second["draft"]["artifact_id"], REQUEST, download=True, s=db)
    assert all(f["ticker"] == "000001.SZ" for f in chain["facts"])
    assert chain["qualitative_claims"][0]["evidence_refs"] == [chain["evidence"][0]["request_id"]]
    print("PASS B01 B03 B05 B20-api B21 B22 B24 B25 PostgreSQL/MinIO report integration", plan_id, flush=True)


def main():
    if not account_mode():
        raise RuntimeError("Run only in the dedicated account-mode acceptance project")
    engine = session_factory().kw["bind"]
    with engine.connect() as connection, connection.begin() as transaction:
        with Session(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            verify(db)
        transaction.rollback()


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
