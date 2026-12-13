"""Transactional result publication and the version/purpose delivery decision."""
import re
from uuid import UUID

from sqlalchemy import func, select

from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.provenance import evidence
from finance_multiagent.application.provenance.locators import locates_content
from finance_multiagent.application.delivery.results import quality as quality
from finance_multiagent.application.research import root_state as root
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest

SENSITIVE_PURPOSES = {"external_publication", "investment_decision"}
FORMATS = {"docx", "pdf", "csv", "xlsx"}
PURPOSES = {"internal_research", *SENSITIVE_PURPOSES}
MAX_CYCLES = 2


_PURPOSE_MENTIONS = {
    "external_publication": re.compile(
        r"(?:对外|向外部|公开|外部)(?:发布|披露|发表|分发|发送|分享)|"
        r"(?:提供给|发送给|发给|提交给|交付给|给|面向|供)(?:外部|机构)?(?:客户|投资者|公众)|external publication", re.I),
    "investment_decision": re.compile(
        r"(?:用于|用作|用来|支持|提交|辅助)(?:投资决策|投决)|(?:投委会|投资委员会)|investment decision", re.I),
}
_NEGATED = re.compile(
    r"(?:不(?:再|要|会|能|得|必|打算|需要)?|禁止|无需|勿|避免|并非|not\s+(?:for\s+)?)"
    r"(?:[将把](?:这份|该|本次)?(?:研究)?(?:报告|研报|成果|材料|结论|结果))?\s*$", re.I)
_UNCERTAIN = re.compile(r"是否|可能|也许|尚未确定|待确认")
_INTERNAL_ONLY = re.compile(r"(?:只|仅)(?:供|用于|限于?|作为)?内部")


def delivery_intent(objective, declared=None, semantic=None):
    require(declared is None or isinstance(declared, str) and declared in PURPOSES,
            "invalid_argument", "交付用途无效")
    purposes = set()
    uncertain = bool(re.search(r"用途(?:待定|不明|未定|尚未确定)|可能对外", objective))
    for clause in re.split(r"[，,。；;！？!?\n]", objective):
        for purpose, mentions in _PURPOSE_MENTIONS.items():
            for match in mentions.finditer(clause):
                if _NEGATED.search(clause[:match.start()]):
                    continue
                purposes.add(purpose)
                uncertain |= bool(_UNCERTAIN.search(clause))
    if semantic in SENSITIVE_PURPOSES:
        purposes.add(semantic)
    if declared:
        return declared, bool(purposes - {declared})
    purpose = next((name for name in _PURPOSE_MENTIONS if name in purposes), "internal_research")
    conflicting = len(purposes) > 1 or bool(purposes and _INTERNAL_ONLY.search(objective))
    return purpose, uncertain or semantic == "unclear" or conflicting


def update_intent(plan, objective, semantic=None):
    config = plan.orchestration["delivery"]
    declared = plan.orchestration["constraints"].get("delivery_purpose")
    purpose, ambiguous = delivery_intent(objective, declared, semantic)
    # Retain an admitted sensitive use through a restart or a less specific later routing decision.
    if config["purpose"] in SENSITIVE_PURPOSES:
        ambiguous |= purpose in SENSITIVE_PURPOSES and purpose != config["purpose"]
        purpose = config["purpose"]
    updated = {**config, "purpose": purpose, "ambiguous": config["ambiguous"] or ambiguous}
    plan.orchestration = {**plan.orchestration, "delivery": updated}
    return updated


def delivery_requirements(objective, constraints):
    purpose, ambiguous = delivery_intent(objective, constraints.get("delivery_purpose"))
    formats = constraints.get("delivery_formats")
    if formats is None:
        selected = set()
        aliases = {"word":"docx", "excel":"xlsx"}
        verb = r"导出|生成|交付|下载|给我|只要|需要|保存(?:成|为)?|另存为|输出|改为|改成|export"
        token = re.compile(rf"(?P<negative>不需要|不要|无需|不用|不必|禁止|不导出)|(?P<verb>{verb})|"
                           r"(?P<format>(?<![a-z])(?:word|docx|pdf|csv|xlsx|excel)(?![a-z]))", re.I)
        for clause in re.split(r"[，,。；;\n]|但(?:是)?", objective):
            requested, negative = False, False
            for match in token.finditer(clause):
                if match.lastgroup == "negative":
                    negative, requested = True, False
                elif match.lastgroup == "verb":
                    requested = True
                else:
                    name = match.group().lower()
                    fmt = aliases.get(name, name)
                    if negative:
                        selected.discard(fmt)
                    elif requested:
                        selected.add(fmt)
        formats = sorted(selected)
    require(isinstance(formats, list) and len(formats) <= 4 and
            all(isinstance(item, str) and item in FORMATS for item in formats), "invalid_argument", "交付格式无效")
    raw_cycles = constraints.get("automatic_review_cycles", MAX_CYCLES)
    require(type(raw_cycles) is int and 0 <= raw_cycles <= MAX_CYCLES,
            "invalid_argument", "自动修正轮次须为 0 到 2")
    formal = bool(re.search(r"正式研报|正式研究报告|深度研究报告|出具研报", objective))
    return {"purpose": purpose, "ambiguous": ambiguous, "formats": sorted(set(formats)), "max_cycles": raw_cycles,
            "required_kind": "report" if formal else None}


def read_evidence(session, plan, ref, *, purpose=None, include_value=True):
    try:
        kind = ref.split("_", 1)[0]
        if kind == "ev":
            item = session.get(EvidenceItem, decode_id(kind, ref), populate_existing=True)
            require(item and item.workspace_id == plan.workspace_id and evidence_scope(session, plan, item.plan_id, ref),
                    "not_found", "结果引用的证据不存在")
            if item.provenance_id:
                check_source(session, item.provenance_id, purpose)
            item = evidence.read_item(session, item) if include_value else evidence.public_item(session, item)
            require(item["availability"] == "available", "source_authorization_required", "证据目前不可复核")
            return source_fields(item)
        if kind == "prv":
            row = session.get(ProvenanceRecord, decode_id(kind, ref), populate_existing=True)
            require(row and row.workspace_id == plan.workspace_id and evidence_scope(session, plan, row.plan_id, ref)
                    and row.status == "ok",
                    "not_found", "结果引用的来源不存在")
            check_source(session, row.id, purpose)
            from finance_multiagent.application.sources.service import read_provenance_result
            raw = read_provenance_result(session, row) if include_value else None
            return source_fields({"value": raw, "source": row.source, "locator": {"response": ref},
                                  "as_of": row.as_of.isoformat() if row.as_of else None})
    except (ValueError, AttributeError) as exc:
        raise DomainError("not_found", "结果引用格式无效") from exc
    raise DomainError("not_found", "结果引用格式无效")


def revision_base(session, plan):
    reference = ((plan.orchestration or {}).get("delivery") or {}).get("process_id")
    process = session.get(db.ReviewProcess, UUID(reference)) if reference else None
    if process and process.parent_version_id:
        return session.get(db.ResultVersion, process.parent_version_id)
    return None


def evidence_scope(session, plan, source_plan_id, ref):
    if source_plan_id == plan.id:
        return True
    base = revision_base(session, plan)
    if base and ref in quality.ResultBody.model_validate(base.body).refs:
        parent_plan = session.get(Plan, base.plan_id)
        return bool(parent_plan and parent_plan.workspace_id == plan.workspace_id and base.plan_id != plan.id
                    and evidence_scope(session, parent_plan, source_plan_id, ref))
    return False


def check_source(session, provenance_id, purpose):
    evidence.require_access(session, provenance_id, "export" if purpose else "read")
    if not purpose or purpose == "internal_research":
        return
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    access = session.get(ProvenanceAccess, provenance_id)
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    saved = session.get(SourcePolicy, access.policy_id) if access else None
    current = evidence.latest(session, saved.workspace_id, saved.source, saved.tool) if saved else None
    require(saved and current and all(purpose in row.use.get("export_purposes", []) for row in (saved, current)),
            "source_authorization_required", "来源未获当前交付用途的导出授权")


def source_fields(item):
    fields = {key: item.get(key) for key in ("value", "unit", "currency", "subject", "period", "locator", "excerpt")}
    fields["missing"] = list(dict.fromkeys([*(item.get("missing") or []),
                                         *([] if locates_content(fields["locator"]) else ["locator"])]))
    if "financial_facts" in item:
        fields["financial_facts"] = item["financial_facts"]
        fields["provenance_id"] = item.get("provenance_id")
    fields["source"] = item.get("origin") or item.get("provider") or item.get("source")
    fields["version"] = item.get("source_version")
    fields["as_of"] = item.get("as_of") or item.get("observed_at")
    value = fields["value"]
    if isinstance(value, dict):
        for key, aliases in {"unit": ("unit",), "subject": ("subject", "ticker", "symbol", "code"),
                             "period": ("period", "date", "as_of", "report_period"),
                             "currency": ("currency",)}.items():
            if fields[key] is None:
                fields[key] = next((str(value[name]) for name in aliases if value.get(name) is not None), None)
    return fields


def source_manifest(session, plan, body, *, purpose=None):
    # Avoid including raw results, associated artifact paths or unlicensed full text in exports.
    metadata = {}
    computed = [claim.calculation_output for claim in body.claims if claim.calculation_output]
    for ref in evidence.source_receipts(session, computed, plan.workspace_id):
        check_source(session, decode_id("prv", ref), purpose)
    for ref in body.refs:
        value = read_evidence(session, plan, ref, purpose=purpose, include_value=False)
        metadata[ref] = {key: safe_source_value(value[key]) for key in ("source", "version", "as_of", "locator", "period", "unit", "currency")}
        if value["missing"]:
            metadata[ref]["missing"] = value["missing"]
        if not purpose and value.get("excerpt"):
            metadata[ref]["excerpt"] = value["excerpt"]
    return metadata


def safe_source_value(value):
    if isinstance(value, dict):
        fields = {"row", "page", "start_page", "end_page", "offset", "paragraph", "chunk_id", "doc_id", "sheet", "cell", "response"}
        return {key: safe_source_value(data) for key, data in value.items() if key in fields}
    if isinstance(value, str):
        if re.search(r"(?i)(?:s3://|file://|[A-Z]:\\|/mnt/|bearer\s|api[_-]?key=|token=)", value):
            return None
        if value.startswith(("http://", "https://")):
            return value.split("?", 1)[0].split("#", 1)[0] if "@" not in value.split("/", 3)[2] else None
        return value[:500]
    return value if value is None or type(value) is int else None


def review_state(session, version_id):
    rows = list(session.scalars(select(db.ReviewRun).where(db.ReviewRun.result_version_id == version_id)))
    return summarize_reviews([row.status for row in rows])


def summarize_reviews(statuses):
    if not statuses or "pending" in statuses:
        return "pending"
    return "passed" if all(status == "passed" for status in statuses) else "blocked"


def confirmation_valid(session, delivery, result, plan):
    if delivery.purpose == "internal_research":
        return True
    row = session.scalar(select(db.Confirmation).where(db.Confirmation.delivery_id == delivery.id))
    return bool(row and row.result_version_id == result.id and row.content_hash == result.content_hash
                and row.purpose == delivery.purpose and row.user_id == initiator(plan))


def initiator(plan):
    return UUID(plan.root_spec["initiator_id"])


def lock_delivery(session, delivery_id):
    return session.get(db.DeliveryRecord, delivery_id, with_for_update=True, populate_existing=True)


def refresh(session, delivery, result, plan):
    formats = dict(session.execute(select(db.Export.format, db.Export.status)
                   .where(db.Export.delivery_id == delivery.id)).all())
    purpose_wait = session.scalar(select(db.PendingAction.id).where(db.PendingAction.delivery_id == delivery.id,
        db.PendingAction.kind == "clarify_purpose", db.PendingAction.status == "pending"))
    state = quality.delivery_state(ready=plan.execution_status == "SUCCEEDED" and not purpose_wait,
        review=review_state(session, result.id), confirmation=confirmation_valid(session, delivery, result, plan),
        required=delivery.required, formats=formats)
    if delivery.status != state:
        delivery.status = state
        if state == "complete":
            delivery.completed_at = now()
            root.emit(session, plan.id, "delivery.completed", {"result_version_id": encode_id("rv", result.id),
                "delivery_record_id": encode_id("dv", delivery.id), "purpose": delivery.purpose})
    return state


def status_view(session, plan):
    config = (plan.orchestration or {}).get("delivery")
    if not config:
        return {}
    current = UUID(config["candidate"]) if config.get("candidate") else None
    record = session.scalar(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == current,
        db.DeliveryRecord.purpose == config["purpose"])) if current else None
    if current and not record:
        record = session.scalar(select(db.DeliveryRecord).where(db.DeliveryRecord.result_version_id == current)
                                .order_by(db.DeliveryRecord.purpose).limit(1))
    return {"result_version_id": encode_id("rv", current) if current else None,
            "delivery_status": record.status if record else "incomplete"}


def public_run_ports(session, plan, ports, *, run=None):
    ports = (evidence.run_content(session, run, ports) if run is not None
             else evidence.redact_result(session, ports, workspace=plan.workspace_id))
    if not ports or not (plan.orchestration or {}).get("delivery"):
        return ports
    public = {key: value for key, value in ports.items() if key not in {"candidate", "structured_result"}}
    ref = public.get("result_version_id")
    if ref:
        result = session.get(db.ResultVersion, decode_id("rv", ref))
        if result:
            try:
                source_manifest(session, plan, quality.ResultBody.model_validate(result.body))
            except DomainError:
                public.pop("summary", None)
    return public


def pending(session, delivery, plan, kind, detail):
    row = session.scalar(select(db.PendingAction).where(db.PendingAction.delivery_id == delivery.id,
        db.PendingAction.kind == kind, db.PendingAction.status == "pending"))
    if row is None:
        row = db.PendingAction(id=new_uuid(), delivery_id=delivery.id, user_id=initiator(plan),
            kind=kind, status="pending", version=1, detail=detail, created_at=now())
        session.add(row)
        session.flush()
        root.emit(session, plan.id, "delivery.action_required", {"action_id": encode_id("pa", row.id), "kind": kind})
    return row


def process_for_run(session, plan):
    state = plan.orchestration["delivery"]
    row = session.get(db.ReviewProcess, UUID(state["process_id"])) if state.get("process_id") else None
    if row is None:
        row = db.ReviewProcess(id=new_uuid(), plan_id=plan.id, logical_id=plan.id,
            parent_version_id=None, requested_by=initiator(plan), max_cycles=state["max_cycles"],
            cycles=0, status="reviewing", created_at=now())
        session.add(row)
        session.flush()
        plan.orchestration = {**plan.orchestration, "delivery": {**state, "process_id": str(row.id)}}
    return row


def add_version(session, plan, run, body):
    document = body.model_dump(mode="json")
    require(len(str(document).encode()) <= 600000, "payload_too_large", "结构化结果过大")
    process = process_for_run(session, plan)
    # All sibling revision plans allocate versions under the original research lock.
    root.locked(session, process.logical_id)
    parent = session.scalar(select(db.ResultVersion).where(db.ResultVersion.process_id == process.id)
                            .order_by(db.ResultVersion.version.desc()).limit(1))
    if parent is None and process.parent_version_id:
        parent = session.get(db.ResultVersion, process.parent_version_id)
    sections = {item.title: item.model_dump(mode="json") for item in body.sections}
    previous = {item["title"]: item for item in parent.body.get("sections", [])} if parent else {}
    affected = sorted(key for key in sections.keys() | previous.keys() if sections.get(key) != previous.get(key))
    number = (session.scalar(select(func.max(db.ResultVersion.version))
                             .where(db.ResultVersion.logical_id == process.logical_id)) or 0) + 1
    result = db.ResultVersion(id=new_uuid(), plan_id=plan.id, workspace_id=plan.workspace_id,
        plan_run_id=run.id, process_id=process.id, logical_id=process.logical_id,
        parent_id=parent.id if parent else None, version=number, content_hash=digest(document)[7:],
        body=document, affected_sections=affected,
        change_summary="响应用户修订或审核发现" if parent else None, created_at=now())
    session.add(result)
    session.flush()
    config = plan.orchestration["delivery"]
    delivery = new_delivery(session, result, config["purpose"], config["formats"])
    process.status = "reviewing"
    root.emit(session, plan.id, "result.created", {"result_version_id": encode_id("rv", result.id), "version": number})
    return result, delivery, process


def new_delivery(session, result, purpose, formats):
    row = db.DeliveryRecord(id=new_uuid(), result_version_id=result.id, purpose=purpose,
                            required=list(formats), status="incomplete")
    session.add(row)
    session.flush()
    return row


def record_review(session, result, process, role, status, *, version, task_id=None):
    row = db.ReviewRun(id=new_uuid(), result_version_id=result.id, cycle=process.cycles, role=role,
                       rule_version=version, status=status, task_id=task_id, created_at=now())
    session.add(row)
    session.flush()
    return row


def add_finding(session, row, severity, location, **detail):
    session.add(db.ReviewFinding(id=new_uuid(), review_run_id=row.id,
        severity=severity, location=location, detail=detail))


def hard_review(session, plan, result, process, body, *, require_fact):
    sources = {}
    for ref in body.refs:
        try:
            sources[ref] = read_evidence(session, plan, ref)
        except DomainError:
            continue
    calculations = {}
    for claim in body.claims:
        if not claim.calculation:
            continue
        try:
            ident = UUID(claim.calculation.removeprefix("calc_"))
        except ValueError:
            continue
        from finance_multiagent.application.provenance.calculations import get_record
        item = get_record(session, ident)
        if item and item.plan_id == plan.id and item.workspace_id == plan.workspace_id:
            calculations[claim.calculation] = calculation_input(session, plan, item, claim, sources)
    checked = quality.checks(body, sources, calculations, require_fact=require_fact)
    if plan.orchestration is not None:
        from finance_multiagent.application.research.contracts.state import checks
        from finance_multiagent.application.research.contracts.state import view
        constraint_checks = checks(session, plan, body.model_dump(mode="json"), sources=sources)
        contract = view(plan)
        if contract:
            contract["last_validation"] = {"revision": contract["revision"], "hash": contract["hash"], "checks": constraint_checks}
            plan.orchestration = {**plan.orchestration, "research_contract": contract}
        for item in constraint_checks:
            checked.append(quality.outcome("constraint_" + item["constraint_id"],
                {"passed": "passed", "violated": "failed", "unverified": "unverifiable"}[item["status"]],
                "research-contract.v1", [], **item))
    # Direct results can cite several providers without ever creating a dependent Task.
    from finance_multiagent.application.provenance.source_conflicts import for_inputs
    try:
        for index, conflict in enumerate(for_inputs(session, plan, list(sources))):
            checked.append(quality.outcome(f"source_conflict_{index}","unverifiable","source-conflict.v1",
                           conflict["evidence"], reason="引用包含同口径的不一致数据，请明确取舍并重绑结论",
                           selected=conflict["selected"]))
    except DomainError as error:
        checked.append(quality.outcome("source_scope","unverifiable","source-conflict.v1",[],
                                      reason=error.message))
    blocked = any(item["outcome"] in {"failed", "unverifiable"} for item in checked)
    from opentelemetry.trace import get_current_span
    get_current_span().set_attribute("review.blocked_rules", sorted({
        c["rule"] for c in checked if c["outcome"] in {"failed", "unverifiable"}}))
    row = record_review(session, result, process, "hard", "blocked" if blocked else "passed", version="s6.v4")
    for item in checked:
        session.add(db.ReviewCheck(id=new_uuid(), review_run_id=row.id, check_key=item["key"],
                                   outcome=item["outcome"], detail=item))
        if item["outcome"] in {"failed", "unverifiable"}:
            add_finding(session, row, "blocker", item["key"], reason=item.get("reason", "数值或范围不一致"),
                        check=item)
    return blocked


def calculation_input(session, plan, item, claim, sources):
    import json
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    metadata = item.metadata_json
    refs = claim.calculation_inputs
    cells = []
    allowed = set(metadata["input_refs"]) | set(metadata.get("provenance_ids", []))
    if claim.calculation_input_bindings:
        refs = [b.evidence_ref for b in claim.calculation_input_bindings]
        try:
            cells = quality.financial_inputs(claim, sources)
        except ValueError as exc:
            return {"binding_error": str(exc)}
        for ref in refs:
            if sources[ref].get("provenance_id") in allowed:
                allowed.add(ref)
    if (claim.calculation_rule not in quality.CALCULATION_RULES or not refs
            or not set(refs) <= allowed
            or not set(refs) <= sources.keys()
            or claim.calculation_output not in {ref["artifact_id"] for ref in metadata["output_refs"]}):
        return {}
    try:
        artifact = session.get(Artifact, decode_id("art", claim.calculation_output))
        require(artifact and artifact.plan_id == plan.id and artifact.size_bytes and artifact.size_bytes <= 64000,
                "not_found", "计算产物不可核验")
        if cells:
            expected = next(o for o in metadata["output_refs"] if o["artifact_id"] == claim.calculation_output)
            require(artifact.workspace_id == plan.workspace_id and artifact.version == expected.get("version")
                    and "sha256:" + artifact.sha256 == expected.get("content_hash"),
                    "provenance_incomplete", "计算产物版本不匹配")
        evidence.require_artifact_access(session, artifact)
        data = json.loads(read_artifact(artifact))
        output = data.get(claim.calculation_output_field or "value") if isinstance(data, dict) else None
        values = [cell["value"] for cell in cells]
        for ref in ([] if cells else refs):
            value = sources[ref]["value"]
            values.append(value.get(claim.calculation_fields.get(ref, "value")) if isinstance(value, dict) else value)
        return {"input_refs": refs, "inputs": values, "code_sha256": metadata["code_ref"],
                "environment": metadata["environment"], "output": output, "parameters": metadata.get("parameters", {}),
                "output_locator": {"field": claim.calculation_output_field or "value"}, "rule": claim.calculation_rule}
    except (DomainError, TypeError, ValueError, KeyError):
        return {}


def findings(session, result_id):
    return list(session.scalars(select(db.ReviewFinding).join(db.ReviewRun, db.ReviewRun.id == db.ReviewFinding.review_run_id)
        .where(db.ReviewRun.result_version_id == result_id).order_by(db.ReviewFinding.id)))


def complete_execution(session, owner, plan, result, delivery, process, body, *, usage=None, checkpoint=None, outputs=None):
    require(review_state(session, result.id) == "passed", "state_conflict", "适用审核尚未通过")
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement

    supplements = session.scalars(select(Supplement.content).where(
        Supplement.plan_id == plan.id, Supplement.status == "applied").order_by(Supplement.created_at, Supplement.id))
    intent = update_intent(plan, "\n".join([plan.inputs["question"], *supplements]))
    delivery.purpose = intent["purpose"]
    process.status = "passed"
    root.finish(session, owner, {**(outputs or {}), "summary": body.summary, "result_version_id": encode_id("rv", result.id)},
                usage=usage, checkpoint=checkpoint)
    if intent["ambiguous"]:
        pending(session, delivery, plan, "clarify_purpose", {"available_actions": ["set_purpose"]})
    else:
        prepare_delivery(session, delivery, result, plan)


def prepare_delivery(session, delivery, result, plan):
    from finance_multiagent.application.delivery.results.exports import enqueue
    if delivery.purpose in SENSITIVE_PURPOSES and not confirmation_valid(session, delivery, result, plan):
        pending(session, delivery, plan, "confirm_delivery", {"available_actions": ["confirm_delivery"]})
    for format in delivery.required:
        enqueue(session, delivery, format)
    refresh(session, delivery, result, plan)


def request_revision(session, result, plan, actor, payload, key, *, request_id=None, turn_id=None):
    from finance_multiagent.application.research import admission as research_admission
    from finance_multiagent.application.operations.audit import record as audit

    root.locked(session, result.logical_id)
    require(actor.id == initiator(plan), "permission_denied", "请由研究发起人提出修订")
    require(session.scalar(select(db.DeliveryRecord.id).where(db.DeliveryRecord.result_version_id == result.id,
        db.DeliveryRecord.status == "complete").limit(1)), "state_conflict", "请基于已交付版本提出修订")
    require(key and 0 < len(key) <= 160, "invalid_argument", "提交修订需要幂等键")
    signature = digest({"parent_id": str(result.id), **payload})
    previous = session.scalar(select(db.ReviewProcess).where(db.ReviewProcess.logical_id == result.logical_id,
        db.ReviewProcess.requested_by == actor.id, db.ReviewProcess.request_key == key))
    if previous:
        require(previous.request_hash == signature, "idempotency_conflict", "同一修订请求内容已变化")
        return session.get(Plan, previous.plan_id), previous
    constraints = {**plan.orchestration.get("constraints", {}), **payload.get("constraints", {})}
    original = plan.inputs.get("original_objective", plan.inputs["question"])
    next_plan = research_admission.admit(session, {"workspace_id": encode_id("ws", result.workspace_id),
        "origin_thread_id": encode_id("th", plan.origin_thread_id) if plan.origin_thread_id else None,
        "objective": "修订既有研究：" + original[:10500] + "\n本次修订要求：" + payload["content"],
        "constraints": constraints, "file_refs": payload.get("file_refs", [])}, turn_id=turn_id)
    from finance_multiagent.application.research.contracts.state import view as contract_view
    inherited = contract_view(plan)
    if inherited:
        inherited.update(initialized=False, processed_sources=[])
        inherited.pop("last_validation", None)
        next_plan.orchestration = {**next_plan.orchestration, "research_contract": inherited,
                                  "constraint_revision_request": payload["content"]}
    next_plan.inputs = {**next_plan.inputs, "original_objective": original}
    config = next_plan.orchestration["delivery"]
    process = db.ReviewProcess(id=new_uuid(), plan_id=next_plan.id, logical_id=result.logical_id,
        parent_version_id=result.id, requested_by=actor.id, request_key=key, request_hash=signature,
        max_cycles=config["max_cycles"], cycles=0, status="reviewing", created_at=now())
    session.add(process)
    next_plan.orchestration = {**next_plan.orchestration, "delivery": {**config, "process_id": str(process.id)}}
    if request_id:
        audit(session, workspace_id=plan.workspace_id, actor=actor, action="delivery.revision", target_type="result_version",
              target_id=result.id, detail={"new_plan_id": str(next_plan.id)}, request_id=request_id)
    return next_plan, process
