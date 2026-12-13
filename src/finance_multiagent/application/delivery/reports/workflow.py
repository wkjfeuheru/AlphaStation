"""Workflow operations on immutable inputs. Publication uses the executor's plan lock."""

import json
import logging
import os
import re
import zlib
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from zipfile import BadZipFile, ZipFile

from sqlalchemy import case, select
from finance_multiagent.application.research import plans
from finance_multiagent.application.delivery.reports import reports
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.infrastructure.persistence.models.approvals import Approval
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid

log = logging.getLogger(__name__)


def eligible_approver(user):
    from finance_multiagent.application.accounts.auth import account_mode

    return bool(user and user.status == "active" and user.role in {"approver", "admin"}
                and (not account_mode() or user.id != LOCAL_USER_ID))


def approval_due_at(base):
    raw = os.getenv("FMA_APPROVAL_SLA_HOURS", "24")
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        require(False, "internal_error", "审批 SLA 配置无效")
    return None if hours <= 0 else base + timedelta(hours=hours)


def default_assignee(session, owner_id):
    from finance_multiagent.application.accounts.auth import account_mode

    if not account_mode():
        return LOCAL_USER_ID
    if eligible_approver(session.get(User, owner_id)):
        return owner_id
    return session.scalar(
        select(User.id)
        .where(User.status == "active", User.role.in_(["approver", "admin"]), User.id != LOCAL_USER_ID)
        .order_by(case((User.role == "approver", 0), else_=1), User.id)
        .limit(1)
    )


def report_metadata(session, plan, submission):
    """Read identity from the frozen submission, including reports published before metadata existed."""
    if "metadata" in submission:
        return submission["metadata"]
    draft = session.get(Artifact, decode_id("art", submission["draft"]["artifact_id"]))
    legacy = {}
    if draft:
        footer = re.search(
            r"(?m)^研究标的：([^\r\n]+)　研究时点：(\d{4}-\d{2}-\d{2})$",
            read_artifact(draft).decode(),
        )
        if footer:
            legacy = {"ticker": footer[1], "as_of": footer[2]}
    return {"title": plan.title, "ticker": legacy.get("ticker"), "as_of": legacy.get("as_of")}


def artifact(session, plan_id, ref, current=False):
    row = session.get(Artifact, decode_id("art", ref["artifact_id"]))
    require(
        row
        and row.plan_id == plan_id
        and row.version == ref["version"]
        and "sha256:" + row.sha256 == ref["content_hash"]
        and (not current or row.is_current),
        "render_binding_mismatch",
        "产物身份、版本或指纹不一致",
    )
    return row


def value(session, pid, ref):
    return json.loads(read_artifact(artifact(session, pid, ref)))


def fact_ids(session, pid, refs):
    return {item["fact_id"] for ref in refs for item in value(session, pid, ref)}


def current_output(s, pid, key, port):
    t = s.scalar(select(Task).where(Task.plan_id == pid, Task.task_key == key))
    r = s.get(TaskRun, t.current_task_run_id) if t and t.current_task_run_id else None
    require(
        t and t.status == "SUCCEEDED" and r and r.status == "succeeded" and not r.superseded_at,
        "render_binding_mismatch",
        "上游执行已失效",
    )
    return r.output_ports[port]


def bound_material(s, pid, submission):
    from finance_multiagent.application.sources.service import read_provenance_result

    facts = [f for ref in submission["facts"] for f in value(s, pid, ref)]
    evidence = [e for ref in submission["evidence"] for e in value(s, pid, ref)]
    records = list(
        s.scalars(
            select(ProvenanceRecord).where(
                ProvenanceRecord.plan_id == pid,
                ProvenanceRecord.status == "ok",
                ProvenanceRecord.request_id.in_([e["request_id"] for e in evidence]),
            )
        )
    )
    by_id = {r.request_id: r for r in records}
    require(
        all(
            e["request_id"] in by_id and e["result_hash"] == by_id[e["request_id"]].result_hash
            for e in evidence
        )
        and all(f["request_id"] in by_id for f in facts),
        "provenance_incomplete",
        "冻结来源链不完整",
    )
    from finance_multiagent.application.delivery.reports.evidence import derived_fact
    from finance_multiagent.application.delivery.reports.evidence import annual_multiple
    from finance_multiagent.application.delivery.reports.evidence import statement_ratios
    from finance_multiagent.application.delivery.reports.evidence import FORMULAS
    from decimal import Decimal

    by_fact = {f["fact_id"]: f for f in facts}
    require(len(by_fact) == len(facts), "provenance_incomplete", "冻结事实标识重复")
    raw_results = {}
    for f in facts:
        upstream = f.get("input_fact_ids")
        if f.get("operation") == "model_script":
            require(f.get("value") not in {None, ""}, "provenance_incomplete", "模型产物缺少数值")
        elif upstream:
            require(
                len(upstream) == 2 and all(key in by_fact for key in upstream),
                "provenance_incomplete",
                "计算输入事实缺失",
            )
            if f["operation"] in FORMULAS:
                require(
                    f in statement_ratios([by_fact[key] for key in upstream]),
                    "provenance_incomplete",
                    "财务公式与冻结事实不符",
                )
            elif f["metric"] == "static_pe":
                model_facts, _ = annual_multiple([by_fact[key] for key in upstream])
                require(model_facts and model_facts[0] == f, "provenance_incomplete", "估值计算与输入不符")
            else:
                recomputed = derived_fact(f["fact_id"], f["operation"], *(by_fact[key] for key in upstream))
                require(recomputed == f, "provenance_incomplete", "计算值与输入不符")
        else:
            record = by_id[f["request_id"]]
            try:
                if record.request_id not in raw_results:
                    raw_results[record.request_id] = read_provenance_result(s, record)
                raw = raw_results[record.request_id]
                for part in f["path"].split("/")[1:]:
                    raw = raw[int(part)] if isinstance(raw, list) else raw[part]
                require(
                    Decimal(str(raw)) == Decimal(str(f["value"])),
                    "provenance_incomplete",
                    "原始值与冻结事实不一致",
                )
            except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
                require(False, "provenance_incomplete", "原始证据指针无效")
    return facts, evidence, records


def verify_pair(s, plan, sub, current=True):
    draft = artifact(s, plan.id, sub["draft"], current)
    compiled = artifact(s, plan.id, sub["report_json"], current)
    require(
        draft.kind == "draft" and compiled.kind == "report_json" and draft.task_run_id == compiled.task_run_id,
        "render_binding_mismatch",
        "草稿与编译结果不属于同次提交",
    )
    doc = json.loads(read_artifact(compiled))
    require(read_artifact(draft).decode() == doc["markdown"], "render_binding_mismatch", "冻结正文不一致")
    require(doc.get("metadata") == sub.get("metadata"), "render_binding_mismatch", "冻结报告元数据不一致")
    return draft, doc


def render_guard(s, plan, ports):
    sub = ports["submitted"]
    draft, doc = verify_pair(s, plan, sub)
    ref = ports["approval"]
    a = s.get(Approval, decode_id("apr", ref["approval_id"]))
    require(
        sub == current_output(s, plan.id, "submit_report", "submitted")
        and ref == current_output(s, plan.id, "approval", "approval")
        and a
        and a.status == "approved"
        and a.plan_id == plan.id
        and a.artifact_id == draft.id
        and a.artifact_version == draft.version
        and not a.superseded_by
        and ref["content_hash"] == sub["draft"]["content_hash"],
        "render_binding_mismatch",
        "审批与本次冻结提交不一致",
    )
    qc = current_output(s, plan.id, "qc", "qc_verdict")
    require(
        qc["passed"] and qc["content_hash"] == ref["content_hash"] and qc["artifact_id"] == ref["artifact_id"],
        "render_binding_mismatch",
        "质量检查与批准版本不一致",
    )
    return doc


def _cached_render(store, bucket, key):
    from minio.error import S3Error

    try:
        obj = store.get_object(bucket, key)
    except S3Error as exc:
        if exc.code not in {"NoSuchKey", "NoSuchObject"}:
            raise
        return None
    try:
        raw = obj.read()
    except Exception:
        log.warning("render cache read failed: %s", key, exc_info=True)
        _remove_cached_render(store, bucket, key)
        return None
    finally:
        obj.close()
        obj.release_conn()
    try:
        with ZipFile(BytesIO(raw)) as pack:
            names = set(pack.namelist())
            missing = [name for name in reports.FINAL if name not in names]
            if missing:
                raise KeyError(missing)
            return {name: pack.read(name) for name in reports.FINAL}
    except (BadZipFile, KeyError, OSError, EOFError, zlib.error):
        log.warning("render cache corrupted: %s", key, exc_info=True)
        _remove_cached_render(store, bucket, key)
        return None


def _remove_cached_render(store, bucket, key):
    try:
        store.remove_object(bucket, key)
    except Exception:
        log.warning("render cache cleanup failed: %s", key, exc_info=True)


def prepare_render(s, plan, ports):
    doc = render_guard(s, plan, ports)
    task = s.scalar(select(Task).where(Task.plan_id == plan.id, Task.task_key == "render"))
    if task and task.status == "SUCCEEDED" and task.current_task_run_id:
        complete = s.get(TaskRun, task.current_task_run_id)
        if complete.status == "succeeded" and complete.resolved_inputs["ports"] == ports:
            return {
                k: read_artifact(artifact(s, plan.id, complete.output_ports[k], True)) for k in reports.FINAL
            }
    _, bundle = skills.resolve(s, "report_comment", fingerprint=plan.template_bundle_ref["fingerprint"])
    template = skills.read_file(bundle, "templates/comment_report.docx")
    # LibreOffice embeds export timestamps and generated font subsets. Publish one complete
    # format set per frozen input so retries return the very same bytes in all formats.
    from sqlalchemy import text
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.shared.serialization import digest

    metadata = report_metadata(s, plan, ports["submitted"])
    recipe = digest(
        [
            "report-render-v2",
            str(plan.id),
            metadata,
            plan.template_bundle_ref["fingerprint"],
            ports["submitted"],
            ports["approval"],
        ]
    ).removeprefix("sha256:")
    s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": recipe})
    store = object_store()
    key = f"report-renders/{plan.workspace_id.hex}/{recipe}.zip"
    cached = _cached_render(store, bucket_name(), key)
    if cached is not None:
        return cached
    cover = SimpleNamespace(title=metadata["title"], inputs=metadata)
    files = reports.render_formats(template, cover, doc["markdown"])
    buffer = BytesIO()
    with ZipFile(buffer, "w") as pack:
        for name, raw in files.items():
            pack.writestr(name, raw)
    size = buffer.tell()
    buffer.seek(0)
    store.put_object(bucket_name(), key, buffer, size, content_type="application/zip")
    return files


def run_internal(s, plan, task, run, rendered):
    from finance_multiagent.application.delivery.artifacts import write_artifact

    ports = run.resolved_inputs["ports"]

    def save(name, data, mime):
        return write_artifact(s, plan, task, run, name, data, kind=name, mime=mime)

    if task.task_key == "submit_report":
        sub = {
            "facts": [ports[k] for k in ("source_facts", "computed_facts", "valuation_facts") if k in ports],
            "evidence": [ports["evidence"]],
            "model_artifact": ports.get("valuation_model_artifact"),
        }
        facts, evidence, _ = bound_material(s, plan.id, sub)
        doc = reports.compile_report(value(s, plan.id, ports["draft_md"]), facts, evidence=evidence)
        from finance_multiagent.application.delivery.reports.evidence import method_notes
        from finance_multiagent.application.delivery.reports.evidence import reporting_dates

        periods = reporting_dates(facts)
        metadata = {
            "title": plan.title,
            "ticker": plan.inputs["ticker"],
            "as_of": plan.inputs["as_of"],
            "reporting_periods": periods,
            "snapshot_only": any(item["pit_quality"] == "snapshot_only" for item in evidence),
        }
        doc["metadata"] = metadata
        sources = (
            periods
            + "\n"
            + method_notes(facts, doc["claims"])
            + "\n\n"
            + "\n".join(f"- {e['source']} · {e['tool']} · {e['as_of']} · {e['request_id']}" for e in evidence)
        )
        doc["markdown"] += (
            f"\n\n研究标的：{plan.inputs['ticker']}　研究时点：{plan.inputs['as_of']}\n\n{sources}\n\n本报告仅供研究参考，所列信息受披露口径与时点限制。\n"
        )
        sub.update(
            metadata=metadata,
            draft=save("draft", doc["markdown"].encode(), "text/markdown"),
            report_json=save("report_json", doc, "application/json"),
        )
        return {"submitted": sub}
    sub = ports["submitted"]
    draft, doc = verify_pair(s, plan, sub)
    if task.task_key == "qc":
        facts, _, records = bound_material(s, plan.id, sub)
        model = value(s, plan.id, sub["model_artifact"]) if sub["model_artifact"] else None
        if model:
            valid_ids = fact_ids(s, plan.id, sub["facts"])
            require(
                isinstance(model, dict) and set(model.get("fact_ids", [])) <= valid_ids,
                "model_binding_mismatch",
                "估值模型引用了未绑定的事实",
            )
        verdict = reports.evaluate(doc, facts, {r.request_id for r in records}, model)
        return {"qc_verdict": {**verdict, **sub["draft"], "artifact_version": draft.version,
                               "qualitative_schema": doc.get("qualitative_schema")}}
    if task.task_key == "approval":
        qc = ports["qc_verdict"]
        require(
            qc["passed"] and qc.get("qualitative_schema") == reports.QUALITATIVE_SCHEMA
            and all(qc[k] == sub["draft"][k] for k in sub["draft"]),
            "approval_blocked",
            "质量检查未通过",
        )
        review = ports.get("review_verdict")
        require(
            not review
            or (
                review["status"] in {"pass", "pass_with_notes"}
                and review["content_hash"] == sub["draft"]["content_hash"]
            ),
            "approval_blocked",
            "独立审核未通过",
        )
        stamp = now()
        a = Approval(
            id=new_uuid(),
            workspace_id=plan.workspace_id,
            plan_id=plan.id,
            task_id=task.id,
            task_run_id=run.id,
            artifact_id=draft.id,
            artifact_version=draft.version,
            status="pending",
            question="是否通过该研报草稿？",
            summary=doc["markdown"].split("\n", 1)[-1][:300],
            risk=doc["sections"][5].get("rendered", doc["sections"][5]["body"]),
            gate_summary=[{"name": k, **v} for k, v in qc["checks"].items()],
            assignee_id=default_assignee(s, s.get(Workspace, plan.workspace_id).owner_id),
            due_at=approval_due_at(stamp),
            created_at=stamp,
            updated_at=stamp,
        )
        s.add(a)
        for old in s.scalars(
            select(Approval).where(
                Approval.task_id == task.id, Approval.id != a.id, Approval.superseded_by.is_(None)
            )
        ):
            old.superseded_by = a.id
        plans.event(
            s,
            plan,
            "approval.requested",
            {
                "approval_id": encode_id("apr", a.id),
                "task_id": encode_id("tk", task.id),
                "artifact_version": draft.version,
                "due_at": a.due_at.isoformat() if a.due_at else None,
                "assignee_id": encode_id("us", a.assignee_id) if a.assignee_id else None,
                **sub["draft"],
            },
        )
        return {}
    require(task.task_key == "render", "workflow_tool_unavailable", "未登记的内部任务")
    render_guard(s, plan, ports)
    return {k: save(k, rendered[k], mime) for k, mime in reports.FINAL.items()}


def check_review(verdict, sub):
    require(
        isinstance(verdict, dict)
        and verdict.get("status") in ("pass", "pass_with_notes", "request_revision")
        and isinstance(verdict.get("findings"), list),
        "review_verdict_invalid",
        "独立审核结论格式无效",
    )
    findings = verdict["findings"]
    require(
        (verdict["status"] == "pass") == (not findings)
        and all(
            isinstance(f, dict)
            and f.get("aspect") in ("fact", "logic", "model")
            and f.get("severity") in ("low", "medium", "high", "critical")
            and all(isinstance(f.get(key), str) and f[key].strip()
                    for key in ("reason", "suggested_action", "finding_id"))
            for f in findings
        ),
        "review_verdict_invalid",
        "审核问题与结论不一致",
    )
    require(
        len({finding["finding_id"] for finding in findings}) == len(findings)
        and all(
            any(isinstance(f.get(field), str) and f[field].strip()
                for field in ("target_task_key", "target_port", "target_section"))
            and isinstance(f.get("evidence_refs"), list) and bool(f["evidence_refs"])
            and all(isinstance(ref, str) and ref.strip() for ref in f["evidence_refs"])
            for f in findings
        ),
        "review_verdict_invalid",
        "审核发现必须提供定位与冻结证据引用",
    )
    require(
        verdict["status"] != "pass_with_notes" or all(f["severity"] in {"low", "medium"} for f in findings),
        "review_verdict_invalid",
        "高危审核发现必须请求修订",
    )
    expected = {**sub["draft"], "artifact_version": sub["draft"]["version"]}
    require(
        all(verdict.get(k, v) == v for k, v in expected.items()),
        "review_verdict_invalid",
        "审核结论绑定了其他版本",
    )
    return {**verdict, **expected}


def validate_review(session, plan, sub, verdict):
    checked = check_review(verdict, sub)
    if not checked["findings"]:
        return checked
    _, doc = verify_pair(session, plan, sub)
    facts, _, records = bound_material(session, plan.id, sub)
    frozen_refs = [sub["draft"], sub["report_json"], *sub["facts"], *sub["evidence"]]
    if sub.get("model_artifact"):
        artifact(session, plan.id, sub["model_artifact"])
        frozen_refs.append(sub["model_artifact"])
    allowed_refs = (
        {fact["fact_id"] for fact in facts}
        | {row.request_id for row in records}
        | {ref["artifact_id"] for ref in frozen_refs}
    )
    titles = {section["title"] for section in doc["sections"]}
    ports = {task.task_key: set(task.outputs_spec) for task in plans.task_rows(session, plan)}
    all_ports = set().union(*ports.values())
    for finding in checked["findings"]:
        key, port, section = (finding.get(k) for k in ("target_task_key", "target_port", "target_section"))
        require(
            (key is None or isinstance(key, str) and key in ports)
            and (port is None or isinstance(port, str) and port in (ports[key] if key else all_ports))
            and (section is None or isinstance(section, str) and section in titles)
            and set(finding["evidence_refs"]) <= allowed_refs,
            "review_verdict_invalid",
            "审核发现引用了未知章节、任务、端口或证据",
        )
    return checked
