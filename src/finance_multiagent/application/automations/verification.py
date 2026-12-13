"""Verify scheduled deliverables against scoped, readable execution records."""
from dataclasses import dataclass, field
import hashlib
import json
from uuid import UUID

from sqlalchemy import select

from finance_multiagent.application.automations.objectives import objectives
from finance_multiagent.application.finance.calculation import receipt_reference
from finance_multiagent.application.provenance import evidence
from finance_multiagent.application.sources.measurements import METRICS, dates, numeric, row_facts, rows
from finance_multiagent.infrastructure.persistence.models import delivery
from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
from finance_multiagent.infrastructure.persistence.models.execution import PlanRun, ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import Artifact, File, Plan, ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.infrastructure.persistence.models.planning import RouteDecision
from finance_multiagent.infrastructure.persistence.models.knowledge import CalculationRecord
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.ids import encode_id, decode_id
from finance_multiagent.shared.serialization import SHANGHAI


@dataclass
class Verdict:
    status: str
    reason: str = ""
    refs: set[str] = field(default_factory=set)
    code: str | None = None

    def public(self):
        return {"status": self.status, "reason": self.reason, "evidence_refs": sorted(self.refs)}


def incomplete(code, message, refs=()):
    return Verdict("incomplete", message, set(refs), code)


def linked_plans(session, turn):
    return session.scalars(select(Plan).join(PlanEvent, PlanEvent.plan_id == Plan.id).where(
        Plan.workspace_id == turn.workspace_id, Plan.origin_thread_id == turn.thread_id,
        PlanEvent.type == "plan.created",
        PlanEvent.payload["origin_turn_id"].astext == encode_id("tu", turn.id))).unique().all()


def execution_status(turn, plans):
    if turn.status in ("queued", "running"):
        return turn.status
    states = {(p.execution_status or p.status).lower() for p in plans} | {turn.status}
    if "waiting" in states:
        return "waiting"
    if states - {"failed", "cancelled", "succeeded"}:
        return "running"
    return next(s for s in ("failed", "cancelled", "succeeded") if s in states)


def data_refs(session, turn, plan_ids, goals, summary):
    symbols, metrics, periods = (set(goals[key]) for key in ("symbols", "metrics", "periods"))
    expected = max(1, len(symbols)) * max(1, len(metrics)) * max(1, len(periods))
    matches = {}
    available = session.scalars(select(ProvenanceRecord).where(
        ProvenanceRecord.workspace_id == turn.workspace_id, ProvenanceRecord.status == "ok",
        ((ProvenanceRecord.turn_id == turn.id) & ProvenanceRecord.plan_id.is_(None)) |
        ProvenanceRecord.plan_id.in_(plan_ids)))
    reported = dates(summary)
    today = now().astimezone(SHANGHAI).date().isoformat()
    for record in available:
        if record.source == "workspace-files" or not record.tool or goals["latest"] and record.cache_hit:
            continue
        ref = encode_id("prv", record.id)
        for row in rows(session, record):
            if not row or row.get("error") or row.get("available") is False:
                continue
            facts = list(row_facts(row))
            if not goals["metrics"] and (row.get("title") or row.get("summary") or row.get("snippet")):
                facts.append(("", "", dates(str(row.get("published_at"))), None))
            for subject, name, days, _ in facts:
                symbol = subject.split(".")[0] if symbols else None
                if symbols and symbol not in symbols:
                    continue
                day = max((d for d in days if d <= today), default="")
                if goals["latest"] and not day:
                    continue
                for metric in metrics or {None}:
                    metric_name = name
                    if metric in {"股价","开盘价","收盘价","最高价","最低价"}:
                        tags = goals.get("adjustments", [])
                        if tags and (len(tags) != 1 or "_"+tags[0] not in name):
                            continue
                        if not tags and ("_前复权" in name or "_后复权" in name):
                            continue
                        if tags:
                            metric_name = name.replace("_"+tags[0], "")
                    if metric and not METRICS[metric].search(metric_name):
                        continue
                    for period in (days & periods if periods else {None}):
                        target = symbol, metric, period
                        prior, refs = matches.get(target, ("", set()))
                        if not goals["latest"] or day >= prior:
                            matches[target] = (day, {ref} if goals["latest"] and day > prior else refs | {ref})
    if len(matches) != expected or goals["latest"] and any(d not in reported for d, _ in matches.values()):
        return set(), []
    return {r for _, refs in matches.values() for r in refs}, [refs for _, refs in matches.values()]


def calculation(value):
    """A successful program exit or a diagnostic message is not a computed result."""
    if not isinstance(value, str):
        return False
    try:
        result = json.loads(value)
    except ValueError:
        return False
    if isinstance(result, (float, int)) and not isinstance(result, bool):
        return numeric(result)
    if not isinstance(result, dict) or result.get("status") not in (None, "ok", "success", "succeeded"):
        return False
    if result.get("error") or result.get("missing") or result.get("excluded"):
        return False
    if any(numeric(result.get(key)) for key in ("result", "value", "difference", "growth_rate", "差值")):
        return True
    comparisons = result.get("comparisons")
    return isinstance(comparisons, list) and bool(comparisons) and all(
        isinstance(item, dict) and numeric(item.get("growth_rate")) for item in comparisons)


def valid_file(session, workspace, ref):
    from finance_multiagent.infrastructure.filesystem.uploads import FileStore
    row = session.get(File, decode_id("file", ref))
    if not row or row.workspace_id != workspace or row.removed_at or not row.size_bytes or not row.storage_uri:
        return None
    evidence.require_receipts(session, evidence.source_receipts(session, [ref], workspace))
    try:
        payload = FileStore().read(row.storage_uri)
    except OSError:
        return None
    return row.path if hashlib.sha256(payload).hexdigest() == row.sha256 else None


def verified_artifact(session, workspace, plan_id, ident, expected=None):
    artifact = session.get(Artifact, ident)
    if not artifact or artifact.workspace_id != workspace or artifact.plan_id != plan_id or not artifact.size_bytes:
        return False
    if expected and (artifact.version != expected["version"] or "sha256:" + artifact.sha256 != expected["content_hash"]):
        return False
    from finance_multiagent.infrastructure.storage.artifact_bytes import artifact_available
    return artifact_available(artifact)


def plan_outputs(session, plan, files, refs, needs):
    run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
    if not run or run.plan_id != plan.id or run.workspace_id != plan.workspace_id or run.status != "succeeded":
        return incomplete("missing_result", "缺少本次研究的有效执行结果")
    ports = run.output_ports or {}
    if not str(ports.get("summary") or "").strip():
        return incomplete("missing_result", "研究没有交付完整结果")
    routes = session.scalars(select(RouteDecision.decision).where(RouteDecision.plan_id == plan.id))
    for route in routes:
        if route.get("status") == "selected" and any(
                r.startswith("data.") for r in route.get("features", {}).get("requirements", [])):
            needs.add("data")
    config = (plan.orchestration or {}).get("delivery")
    if config:
        if not ports.get("result_version_id"):
            return incomplete("missing_result", "未找到研究成果版本")
        version = session.get(delivery.ResultVersion, decode_id("rv", ports["result_version_id"]))
        if not version or version.plan_id != plan.id or version.workspace_id != plan.workspace_id:
            return incomplete("missing_result", "研究成果版本不匹配")
        record = session.scalar(select(delivery.DeliveryRecord).where(
            delivery.DeliveryRecord.result_version_id == version.id, delivery.DeliveryRecord.purpose == config["purpose"]))
        if not record:
            return incomplete("missing_delivery", "缺少成果交付记录")
        if session.scalar(select(delivery.PendingAction.id).where(
                delivery.PendingAction.delivery_id == record.id, delivery.PendingAction.status == "pending")):
            return Verdict("waiting")
        for export in session.scalars(select(delivery.Export).where(
                delivery.Export.delivery_id == record.id, delivery.Export.format.in_(record.required))):
            if export.status in ("running", "pending"):
                return Verdict("running")
            if export.status != "succeeded" or not verified_artifact(session, plan.workspace_id, plan.id, export.artifact_id):
                return incomplete("missing_export", "所需导出文件未成功交付")
            files[encode_id("art", export.artifact_id)] = "." + export.format
        if record.status != "complete":
            return incomplete("missing_delivery", "研究成果未通过交付核验")
        refs.add(ports["result_version_id"])
    refs.add(encode_id("pl", plan.id))
    return ports


def verified_financial_outputs(session, plan, ports):
    """Bind scheduled calculations to the same frozen fields and output as delivery review."""
    from finance_multiagent.application.delivery.results import quality, service
    from finance_multiagent.application.provenance.calculations import get_record
    ident = decode_id("rv", ports["result_version_id"])
    version = session.get(delivery.ResultVersion, ident)
    if service.review_state(session, ident) != "passed":
        return {}
    outputs = {}
    for claim in quality.ResultBody.model_validate(version.body).claims:
        if not claim.calculation_input_bindings or not claim.calculation or claim.kind != "calculation":
            continue
        try:
            execution = UUID(claim.calculation.removeprefix("calc_"))
        except ValueError:
            continue
        record = get_record(session, execution)
        if not record or record.plan_id != plan.id or record.workspace_id != plan.workspace_id:
            continue
        sources = {ref: service.read_evidence(session, plan, ref) for ref in claim.evidence}
        calculation_data = service.calculation_input(session, plan, record, claim, sources)
        outcome = quality.check_claim(claim, sources, {claim.calculation: calculation_data})
        if outcome["outcome"] == "passed":
            outputs.setdefault(str(execution), set()).update(
                sources[b.evidence_ref]["provenance_id"] for b in claim.calculation_input_bindings)
    return outputs


def verify(session, turn, snapshot):
    if turn.status in ("queued", "running"):
        return Verdict(turn.status)
    plans = linked_plans(session, turn)
    state = execution_status(turn, plans)
    if state != "succeeded":
        return Verdict(state)
    answer = turn.answer_json or {}
    declaration = snapshot.get("declaration")
    if not plans and (not declaration or not (answer.get("content") or "").strip()):
        return incomplete("unverified_answer", "缺少可核实的任务答复")
    text = turn.input_json["content"]
    goals = snapshot.get("goals") or objectives(text)
    needs = set(goals["required"])
    if declaration:
        delegated = declaration["completion"] == "delegated" and plans
        if not delegated and (declaration["completion"] != "complete" or
                              not all(item["fulfilled"] for item in declaration["objectives"])):
            missing = {item["evidence"] for item in declaration["objectives"] if not item["fulfilled"]}
            descriptions = {"file": "要求的文件未交付", "data": "未取得要求的数据", "calculation": "未完成要求的计算",
                            "plan": "研究未完成", "ptc": "程序未完成", "answer": "未完整回答问题"}
            reason = "、".join(descriptions[key] for key in sorted(missing)) or "答复未完成全部目标"
            return incomplete("partial_answer", reason + "，详情见对话")
        needs.update(item["evidence"] for item in declaration["objectives"])
    if "plan" in needs and not plans:
        return incomplete("missing_plan", "没有找到关联研究计划")
    refs, files, summaries, calculated = set(), {}, [], set()
    for plan in plans:
        ports = plan_outputs(session, plan, files, refs, needs)
        if isinstance(ports, Verdict):
            return ports
        summaries.append(str(ports["summary"]))
        receipt = receipt_reference(ports)
        if receipt and verified_artifact(session, turn.workspace_id, plan.id,
                                         decode_id("art", receipt["artifact_id"]), receipt):
            calculated.add(receipt["artifact_id"])
    plan_ids = [p.id for p in plans]
    groups = []
    if "data" in needs:
        # A calculator receipt for user-entered numbers cannot establish data lineage.
        calculated.clear()
        sources, groups = data_refs(session, turn, plan_ids, goals, "\n".join(summaries) or answer.get("content", ""))
        if not sources:
            return incomplete("missing_data", "未取得匹配标的、指标及数据时间的有效数据", refs)
        refs.update(sources)
    verified = {}
    financial = False
    if groups and "calculation" in needs:
        from finance_multiagent.application.sources.financial_facts import TOOLS
        financial = bool(session.scalar(select(ProvenanceRecord.id).where(
            ProvenanceRecord.workspace_id == turn.workspace_id, ProvenanceRecord.source == "iwencai",
            ProvenanceRecord.tool.in_([*TOOLS, *("iwencai::"+name for name in TOOLS)]),
            ProvenanceRecord.id.in_([decode_id("prv", ref) for ref in sources])).limit(1)))
    if financial:
        for plan in plans:
            run = session.get(PlanRun, plan.current_plan_run_id)
            ports = run.output_ports or {}
            if ports.get("result_version_id"):
                verified.update(verified_financial_outputs(session, plan, ports))

    def bound(identifier, output):
        if not financial:
            return calculation(output)
        try:
            key = str(UUID(str(identifier).removeprefix("calc_")))
        except ValueError:
            return False
        return all(group.intersection(verified.get(key, ())) for group in groups)

    programs = set()
    if "ptc" in needs or "calculation" in needs:
        for call in session.scalars(select(ToolInvocation).where(
                ToolInvocation.workspace_id == turn.workspace_id, ToolInvocation.plan_id.in_(plan_ids),
                ToolInvocation.tool == "execute_code", ToolInvocation.status == "succeeded")):
            result = call.result or {}
            if not result.get("execution_id") or result.get("missing") or result.get("needs_planning"):
                continue
            try:
                execution_id = UUID(str(result["execution_id"]))
            except ValueError:
                continue
            record = session.get(CalculationRecord, execution_id)
            if not record or record.workspace_id != turn.workspace_id or record.plan_id != call.plan_id:
                continue
            if not all(group.intersection(call.provenance_ids) for group in groups):
                continue
            evidence.require_receipts(session, call.provenance_ids)
            if bound(execution_id, result.get("summary")):
                calculated.add(result["execution_id"])
                programs.add(result["execution_id"])
            elif "calculation" not in needs and groups:
                try:
                    output = json.loads(result.get("summary") or "{}")
                except ValueError:
                    continue
                if isinstance(output, dict) and output.get("status") == "ok" and not output.get("error"):
                    programs.add(result["execution_id"])
    if "ptc" in needs and not programs:
        return incomplete("missing_program", "未找到包含所需输入和可核验结果的程序执行记录", refs)
    refs.update(programs)
    if "file" in needs or "calculation" in needs:
        for call in session.scalars(select(WorkspaceToolCall).where(
                WorkspaceToolCall.workspace_id == turn.workspace_id, WorkspaceToolCall.status == "succeeded",
                (WorkspaceToolCall.state["turn_id"].astext == str(turn.id)) |
                WorkspaceToolCall.state["plan_id"].astext.in_([str(i) for i in plan_ids]))):
            result = call.result or {}
            if call.tool == "bash" and result.get("exit_code") == 0 and not result.get("timed_out") and (
                    result.get("calculation_ref") and result.get("result_hash") and bound(result["calculation_ref"], result.get("stdout"))
                    and all(group.intersection(result.get("provenance_ids", [])) for group in groups)):
                evidence.require_receipts(session, result.get("provenance_ids", []))
                calculated.add(result["calculation_ref"])
            if "file" in needs:
                for ref in result.get("file_ids", []):
                    path = valid_file(session, turn.workspace_id, ref)
                    if path:
                        files[ref] = path
    if "calculation" in needs:
        if not calculated:
            return incomplete("missing_calculation", "缺少与本次输入匹配的有效计算结果", refs)
        refs.update(calculated)
    if "file" in needs:
        if not files or not all(any(p.lower().endswith("." + fmt) for p in files.values()) for fmt in goals["formats"]) or (
                not all(any(p.split("/")[-1] == name for p in files.values()) for name in goals["files"])):
            return incomplete("missing_file", "所需文件未生成或无法读取", refs)
        refs.update(files)
    return Verdict("succeeded", refs=refs)
