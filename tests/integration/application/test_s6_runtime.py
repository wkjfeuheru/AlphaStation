"""Isolated PostgreSQL/MinIO verification of the S6 completion gate and job recovery."""
import asyncio
from datetime import timedelta
from io import BytesIO
from pathlib import Path
import json
import os
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from sqlalchemy import select


from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.delivery.results import service as result_delivery
from finance_multiagent.application.delivery.results import exports as result_exports
from finance_multiagent.application.delivery.results import quality as result_quality
from finance_multiagent.application.delivery.results import review as result_runtime
from finance_multiagent.application.research import root_state as root
from finance_multiagent.shared.clock import now
from finance_multiagent.application.delivery.results.quality import ResultBody

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated S6 database required")


@pytest.fixture(scope="module", autouse=True)
def artifact_bucket(factory):
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.infrastructure.storage.objects import object_store
    storage = object_store()
    if not storage.bucket_exists(bucket_name()):
        storage.make_bucket(bucket_name())


def configuration(factory, plan_id, *, purpose="internal_research", formats=()):
    with factory() as session:
        plan = root.locked(session, plan_id)
        plan.orchestration = {**plan.orchestration, "delivery": {
            **plan.orchestration["delivery"], "purpose": purpose, "formats": list(formats)}}
        session.commit()


def close(factory, plan_id, body):
    with factory() as session:
        owner = root.claim(session, plan_id)
        session.commit()
        from finance_multiagent.application.research.contracts.state import prepare
        assert prepare(owner)
        plan, run = root.guard(session, owner)
        result_runtime.start_review(session, owner, plan, run, body)
        session.commit()
        result = session.scalar(select(db.ResultVersion).where(db.ResultVersion.plan_id == plan_id)
                                .order_by(db.ResultVersion.version.desc()).limit(1))
        job = session.scalar(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == result.id))
        return result.id, job.id


def test_hard_failure_requires_user_after_two_corrections(factory, planned):
    body = ResultBody(summary="结果 42", claims=[result_quality.Claim(key="metric", kind="fact", text="结果",
        value="42", evidence=["ev_" + uuid4().hex])])
    for _ in range(3):
        result_id, delivery_id = close(factory, planned, body)
    with factory() as session:
        version = session.get(db.ResultVersion, result_id)
        process = session.get(db.ReviewProcess, version.process_id)
        states = list(session.scalars(select(db.ResultVersion).where(db.ResultVersion.process_id == process.id)
                                      .order_by(db.ResultVersion.version)))
        pending = session.scalar(select(db.PendingAction).where(db.PendingAction.delivery_id == delivery_id))
        assert [row.version for row in states] == [1, 2, 3]
        assert [row.parent_id for row in states] == [None, states[0].id, states[1].id]
        assert len({row.content_hash for row in states}) == 1
        assert process.cycles == 2 and process.status == "blocked"
        assert session.get(Plan, planned).execution_status == "WAITING"
        assert pending.kind == "resolve_blocker"
        assert result_delivery.review_state(session, result_id) == "blocked"
        assert session.get(db.DeliveryRecord, delivery_id).status == "incomplete"


def test_required_pdf_failure_is_explicit_and_retry_does_not_rerun_research(factory, planned, monkeypatch):
    from docx import Document
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    from finance_multiagent.application.delivery.results import render as result_render

    configuration(factory, planned, formats=("pdf", "docx"))
    disclosures = ["固定汇率假设", "历史区间有限", "海外覆盖有限"]
    fixture = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists()) / "tests" / "fixtures" / "disclosed-result.json"
    body = ResultBody.model_validate_json(fixture.read_bytes())
    result_id, delivery_id = close(factory, planned, body)
    with factory() as session:
        jobs = {row.format: row.id for row in session.scalars(select(db.Export).where(db.Export.delivery_id == delivery_id))}
        run_ids = list(session.scalars(select(PlanRun.id).where(PlanRun.plan_id == planned)))
        claimed = result_exports.claim(session, jobs["docx"])
        session.get(db.Export, claimed[0]).lease_until = now() - timedelta(seconds=1)
        session.commit()
    assert result_exports.process_one(jobs["docx"])
    render = result_render.render

    def fail(format, *args, **kwargs):
        if format == "pdf":
            raise RuntimeError("controlled renderer failure")
        return render(format, *args, **kwargs)

    monkeypatch.setattr(result_render, "render", fail)
    assert result_exports.process_one(jobs["pdf"])
    assert not result_exports.process_one(jobs["pdf"])
    with factory() as session:
        pdf, docx = [session.get(db.Export, jobs[kind]) for kind in ("pdf", "docx")]
        assert pdf.status == "failed" and pdf.attempt == 1
        assert docx.status == "succeeded" and docx.attempt == 1
        assert session.get(db.DeliveryRecord, delivery_id).status == "incomplete"
        original_docx = docx.artifact_id
        document = Document(BytesIO(read_artifact(session.get(Artifact, original_docx))))
        paragraphs = [p.text for p in document.paragraphs]
        assert "概念说明与研究声明" in paragraphs
        assert all(line in paragraphs for line in disclosures)
        result_exports.retry(session, pdf)
        session.commit()
    monkeypatch.setattr(result_render, "render", render)
    assert result_exports.process_one(jobs["pdf"])
    with factory() as session:
        pdf = session.get(db.Export, jobs["pdf"])
        assert pdf.status == "succeeded" and pdf.attempt == 2
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(read_artifact(session.get(Artifact, pdf.artifact_id))))
        pdf_text = "".join(page.extract_text() for page in reader.pages).replace(" ", "")
        assert all(line in pdf_text for line in disclosures)
        assert session.get(db.Export, jobs["docx"]).artifact_id == original_docx
        assert session.get(db.DeliveryRecord, delivery_id).status == "complete"
        assert list(session.scalars(select(PlanRun.id).where(PlanRun.plan_id == planned))) == run_ids
        assert session.get(db.ResultVersion, result_id).version == 1


def test_research_report_dispatches_both_roles_checks_receipts_and_versions(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import orchestration as planning_runtime

    body = ResultBody(summary="行业判断", kind="analysis")
    result_id, delivery_id = close(factory, planned, body)
    with factory() as session:
        result = session.get(db.ResultVersion, result_id)
        rows = list(session.scalars(select(db.ReviewRun).where(db.ReviewRun.result_version_id == result.id)))
        assert {row.role: row.status for row in rows} == {"hard":"passed", "reviewer":"pending", "risk":"pending"}
        assert session.get(Plan, planned).execution_status == "WAITING"
        assert session.get(db.DeliveryRecord, delivery_id).status == "incomplete"
        owners = branch_runtime.claim(session, planned, capacity=2, validate=lambda *_: "fixture")
        assert len(owners) == 2
        expected_hash = result.content_hash
        session.commit()

    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.application.research import subagent_worker as subagent_runtime
    from finance_multiagent.application.research import execution as task_runtime
    seen = []
    def model(**kwargs):
        assert kwargs["output_schema"] is subagent_runtime.ReviewSummary
        tools = {tool.name: tool for tool in kwargs["tools"]}
        def call(tool, args):
            token = tool_call_id.set(uuid4().hex)
            try:
                return json.loads(tools[tool].invoke(args))
            finally:
                tool_call_id.reset(token)
        ref = json.loads(kwargs["user_text"])["material_refs"][0]
        page = call("read", {"ref": ref})
        material = json.loads(page["text"])
        assert page["next_offset"] is None and material["hash"] == expected_hash
        if any(entry["name"] == "review.check" for entry in call("tool_search", {})):
            call("tool_load", {"name": "review.check"})
            checked = call("review.check", {"ref": ref, "kind": "exists"})
            assert checked["outcome"] == "matched"
        seen.append(material["version"])
        return json.dumps({"reviewed_hash": material["hash"], "summary": "审核完成", "findings": []}), {}, None

    monkeypatch.setattr(subagent_runtime, "run_agent", model)
    for owner in owners:
        subagent_runtime.execute(owner, registry=task_runtime.REGISTRY)
    assert seen == [encode_id("rv", result_id)] * 2
    with factory() as session:
        plan = root.locked(session, planned)
        planning_runtime.advance(session, plan)
        owner = root.claim(session, planned)
        session.commit()
        plan, _ = root.guard(session, owner)
        assert result_runtime.after_review(session, owner, plan)
        session.commit()
        assert result_delivery.review_state(session, result_id) == "passed"
        assert session.get(db.DeliveryRecord, delivery_id).status == "complete"
        assert {task.brief["role_id"] for task in session.scalars(select(Task).where(Task.plan_id == planned))} == {"reviewer","risk"}


def test_owner_confirmation_and_user_revision_bind_immutable_version(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.composition.web import app
    from finance_multiagent.application.accounts.auth import hash_password

    configuration(factory, planned, purpose="external_publication")
    result_id, delivery_id = close(factory, planned, ResultBody(summary="这是一段方法说明"))
    with factory() as session:
        plan = session.get(Plan, planned)
        actor = session.get(User, result_delivery.initiator(plan))
        actor.password_hash = hash_password("s6-fixture-password")
        stranger = User(id=uuid4(),email=f"{uuid4()}@test.invalid",display_name="other",
                        role="admin",password_hash=actor.password_hash)
        session.add(stranger)
        session.flush()
        emails = actor.email, stranger.email
        pending = session.scalar(select(db.PendingAction).where(db.PendingAction.delivery_id == delivery_id))
        public_action = encode_id("pa", pending.id)
        content_hash = session.get(db.ResultVersion, result_id).content_hash
        session.commit()

    version = encode_id("rv", result_id)
    path = f"/api/v1/pending-actions/{public_action}/responses"
    decision = {"action":"confirm_delivery","expected_version":1,"result_version_id":version,
                "content_hash":content_hash,"purpose":"external_publication"}

    async def flow():
        transport = httpx.ASGITransport(app=app)
        for email, is_owner in zip(emails, (True, False), strict=True):
            async with httpx.AsyncClient(transport=transport,base_url="https://test") as client:
                login = await client.post("/api/v1/auth/login",json={"email":email,"password":"s6-fixture-password"})
                assert login.status_code == 200, login.text
                client.headers["x-csrf-token"]=login.json()["csrf_token"]
                if not is_owner:
                    denied = await client.post(path,json=decision)
                    assert denied.status_code == 404, denied.text
                    continue
                denied = await client.post(path,json={**decision,"purpose":"investment_decision"})
                assert denied.status_code == 409, denied.text
                accepted = await client.post(path,json=decision)
                assert accepted.status_code == 200, accepted.text
                assert (await client.post(path,json=decision)).status_code == 200
                revision = await client.post(f"/api/v1/result-versions/{version}/revisions",
                    headers={"Idempotency-Key":"s6-revision-fixture"},json={"content":"补充方法的适用范围"})
                assert revision.status_code == 202, revision.text
                again = await client.post(f"/api/v1/result-versions/{version}/revisions",
                    headers={"Idempotency-Key":"s6-revision-fixture"},json={"content":"补充方法的适用范围"})
                assert again.json() == revision.json()
    asyncio.run(flow())
    with factory() as session:
        saved = session.get(db.ResultVersion, result_id)
        revisions = list(session.scalars(select(db.ReviewProcess).where(db.ReviewProcess.parent_version_id == result_id)))
        assert len(revisions) == 1 and revisions[0].cycles == 0 and revisions[0].max_cycles == 2
        assert saved.content_hash == content_hash and saved.version == 1
        assert session.get(db.DeliveryRecord, delivery_id).status == "complete"


def test_data_exports_bind_evidence_and_block_after_revocation(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact

    configuration(factory, planned, formats=("csv", "xlsx"))
    with factory() as session:
        plan = session.get(Plan, planned)
        source = SourcePolicy(id=uuid4(), source="s6-fixture", tool="read", version=1, workspace_id=plan.workspace_id,
            basis="isolated controlled source", use={"retention":"response","retention_days":1,"read":True,"export":True},
            created_at=now(),valid_until=now()+timedelta(days=1))
        receipt = ProvenanceRecord(id=uuid4(), workspace_id=plan.workspace_id, plan_id=plan.id, agent="leader",
                                    source=source.source, tool=source.tool, status="ok", created_at=now())
        session.add_all((source, receipt))
        session.flush()
        access = ProvenanceAccess(provenance_id=receipt.id, policy_id=source.id, workspace_id=plan.workspace_id,
                                  expires_at=now()+timedelta(days=1), state="available")
        item = EvidenceItem(id=uuid4(), workspace_id=plan.workspace_id, plan_id=plan.id, provenance_id=receipt.id,
            ordinal=0, metadata_json={"value":"24","unit":"元", "source_version":"v2025", "subject":"样本",
                "period":"2025","locator":{"row":1},"source":"受控样本","excerpt":"样本数值"}, created_at=now())
        session.add_all((access, item))
        ref, policy_id = encode_id("ev", item.id), source.id
        session.commit()

    body = ResultBody(summary="样本金额24元", claims=[
        result_quality.Claim(key="amount",kind="fact",text="样本金额",value="24",
                              unit="元",subject="样本",period="2025",evidence=[ref])],
        tables=[result_quality.DataTable(key="amount",columns=["主体","金额"],units={"金额":"元"},period="2025",
            rows=[result_quality.TableRow(values=["样本","24"],evidence=[ref],column_claims={"金额":"amount"})])])
    _, delivery_id = close(factory, planned, body)
    with factory() as session:
        jobs = {row.format:row.id for row in session.scalars(select(db.Export).where(db.Export.delivery_id==delivery_id))}
    assert all(result_exports.process_one(job) for job in jobs.values())
    with factory() as session:
        csv_job, xlsx_job = [session.get(db.Export, jobs[kind]) for kind in ("csv","xlsx")]
        assert csv_job.status == xlsx_job.status == "succeeded"
        assert session.get(db.DeliveryRecord, delivery_id).status == "complete"
        csv_artifact = session.get(Artifact, csv_job.artifact_id)
        result_exports.artifact_access(session, csv_artifact)
        with ZipFile(BytesIO(read_artifact(csv_artifact))) as archive:
            manifest = json.loads(archive.read("sources.json"))
            assert manifest["evidence"][ref]["locator"] == {"row":1}
            assert manifest["data_files"][0]["rows"][0]["field_evidence"]["金额"] == [ref]
        with ZipFile(BytesIO(read_artifact(session.get(Artifact,xlsx_job.artifact_id)))) as archive:
            assert "来源说明" in archive.read("xl/workbook.xml").decode()
            assert ref in archive.read("xl/worksheets/sheet1.xml").decode()
        original = session.get(SourcePolicy, policy_id)
        session.add(SourcePolicy(id=uuid4(), source=original.source, tool=original.tool, version=2,
            workspace_id=original.workspace_id, basis="isolated authorization withdrawal",
            use={**original.use, "export":False}, created_at=now(), valid_until=original.valid_until))
        session.commit()
        with pytest.raises(DomainError, match="授权"):
            result_exports.artifact_access(session, csv_artifact)


@pytest.mark.parametrize("mode", ["direct", "planning", "ptc", "hybrid"])
@pytest.mark.parametrize("requires_data", [True, False])
def test_all_modes_keep_admitted_fact_obligation_after_reroute(factory, planned, mode, requires_data):
    from finance_multiagent.application.research.admission import record_decision
    from finance_multiagent.application.research.routing import Decision

    with factory() as session:
        plan = root.locked(session, planned)
        for step, requirements in [("direct", ["data.market"] if requires_data else []), (mode, [])]:
            record_decision(session, plan, Decision("selected", step, step, None, "fixture",
                {"requirements": requirements}, {}))
        session.commit()
    version_id, delivery_id = close(factory, planned, ResultBody(summary="说明文字"))
    with factory() as session:
        hard = session.scalar(select(db.ReviewRun).where(db.ReviewRun.result_version_id == version_id,
                                                         db.ReviewRun.role == "hard"))
        assert hard.status == ("blocked" if requires_data else "passed")
        record = session.get(db.DeliveryRecord, delivery_id)
        assert record.status == ("incomplete" if requires_data else "complete")


def test_admitted_delivery_intent_requires_owner_before_completion(factory, planned):
    from finance_multiagent.application.research import admission as research_admission
    from finance_multiagent.application.accounts.auth import actor_id

    for objective, hint in [
        ("将研究报告提供给外部客户作为正式投资建议", None),
        ("整理一份供订阅者通讯刊用的材料", "external_publication"),
    ]:
        with factory() as s:
            original = s.get(Plan, planned)
            token = actor_id.set(result_delivery.initiator(original))
            try:
                features = {"intent": "research", "scope": {}, "completion": "提供材料", "dynamic": True,
                            "programmatic": False, "missing": [], "reason": "方法说明"}
                if hint:
                    features["delivery_purpose"] = hint
                plan = research_admission.admit(s, {"workspace_id": encode_id("ws", original.workspace_id),
                                                     "objective": objective}, classify=lambda _: features)
                plan_id = plan.id
                s.commit()
            finally:
                actor_id.reset(token)
        _, record_id = close(factory, plan_id, ResultBody(summary="方法说明"))
        with factory() as s:
            record = s.get(db.DeliveryRecord, record_id)
            assert record.purpose == "external_publication"
            assert record.status == "incomplete"
            pending = s.scalar(select(db.PendingAction).where(db.PendingAction.delivery_id == record_id))
            assert pending.kind == "confirm_delivery" and pending.user_id == result_delivery.initiator(s.get(Plan, plan_id))


@pytest.mark.parametrize("from_supplement", [False, True])
def test_completion_rechecks_external_use_on_inflight_research(factory, planned, from_supplement):
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement

    objective = "将研究报告提供给外部客户"
    with factory() as s:
        plan = root.locked(s, planned)
        if from_supplement:
            s.add(Supplement(id=uuid4(), plan_id=plan.id, user_id=result_delivery.initiator(plan),
                             content=objective, file_refs=[], status="applied",
                             applied_plan_version=plan.plan_version, created_at=now()))
        else:
            # Previously admitted with the old, internal default.
            plan.inputs = {**plan.inputs, "question": objective}
        s.commit()
    _, record_id = close(factory, planned, ResultBody(summary="方法说明"))
    with factory() as s:
        record = s.get(db.DeliveryRecord, record_id)
        assert record.purpose == "external_publication" and record.status == "incomplete"
        pending = s.scalar(select(db.PendingAction).where(db.PendingAction.delivery_id == record_id))
        assert pending.kind == "confirm_delivery"
