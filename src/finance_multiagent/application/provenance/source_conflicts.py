"""Compare authorized, versioned facts consumed by the same research step."""
from collections import defaultdict
from decimal import Decimal
import os

from sqlalchemy import select

from finance_multiagent.application.sources.observations import normalized_fact
from finance_multiagent.application.sources.observations import standard_date
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.provenance import evidence

SCOPE = ("subject", "metric", "period", "currency", "unit", "consolidation", "revision")


def compare(rows, priority):
    groups = defaultdict(list)
    for ref, origin, fact in rows:
        groups[tuple(fact.get(k) for k in SCOPE)].append((ref, origin, Decimal(fact["value"])))
    conflicts = []
    for scope, entries in groups.items():
        if len({v for _, _, v in entries}) == 1:
            continue
        origins = {origin for _, origin, _ in entries}
        preferred = next((name for name in priority if name in origins), None)
        matches = [(ref, v) for ref, origin, v in entries if preferred and origin == preferred]
        winner = matches[0][0] if all(scope) and len({v for _, v in matches}) == 1 else None
        conflicts.append({"scope": dict(zip(SCOPE, scope)), "evidence": [ref for ref, _, _ in entries],
                          "selected": winner, "reason": "configured_source_priority" if winner else "unresolved"})
    return conflicts


def for_inputs(session, plan, values):
    refs = set(evidence.material_refs(values))
    receipts = [decode_id("prv", ref) for ref in refs if ref.startswith("prv_")]
    ids = [decode_id("ev", ref) for ref in refs if ref.startswith("ev_")]
    if not receipts and not ids:
        return []
    query = select(EvidenceItem).where(EvidenceItem.workspace_id == plan.workspace_id,
        EvidenceItem.metadata_json["kind"].astext == "data",
        (EvidenceItem.id.in_(ids) | EvidenceItem.provenance_id.in_(receipts))).order_by(EvidenceItem.id)
    from finance_multiagent.application.delivery.results.service import evidence_scope
    rows = []
    access = {}
    legacy_rows = {}
    parents = {}
    for item in session.scalars(query):
        ref = encode_id("ev",item.id)
        require(evidence_scope(session,plan,item.plan_id,ref), "permission_denied", "证据不在当前研究范围内")
        parent = item.provenance_id
        if parent not in access:
            access[parent] = evidence.access_state(session,parent)
        require(access[parent]=="available","source_authorization_required","来源当前无法复核")
        view = item.metadata_json
        fact = view.get("normalized_fact")
        if "normalized_fact" not in view:
            from finance_multiagent.application.sources.service import read_provenance_result
            if parent not in legacy_rows:
                receipt = session.get(ProvenanceRecord,parent)
                legacy_rows[parent] = read_provenance_result(session,receipt).get("items",[])
            raw = legacy_rows[parent]
            require(0<=item.ordinal<len(raw) and digest(raw[item.ordinal])==view.get("content_hash"),
                    "provenance_incomplete","历史证据与冻结行不一致")
            row = raw[item.ordinal]
            fact = normalized_fact(row,standard_date(view.get("period")),row.get("revision_basis") or row.get("revision"))
        if "financial_facts" not in view and view.get("channel") == "iwencai":
            view = evidence.read_item(session, item)
        for cell in view.get("financial_facts", {}).values():
            if cell["missing"]:
                continue
            parents[ref] = encode_id("prv", parent)
            scope = dict(cell, metric="|".join(str(cell.get(k) or "") for k in
                         ("metric","adjustment","accounting_basis","window")))
            rows.append((ref, view.get("registered_origin") or view.get("provider") or view.get("channel"), scope))
        if fact:
            parents[ref] = encode_id("prv",parent)
            rows.append((ref, view.get("registered_origin") or view.get("provider") or view.get("channel"), fact))
    cutoff = ((plan.orchestration or {}).get("constraints",{}).get("as_of") or
              (plan.root_spec or {}).get("brief",{}).get("research_scope",{}).get("as_of"))
    priority = [] if cutoff else [v.strip() for v in os.getenv("FMA_SOURCE_PRIORITY","").split(",") if v.strip()]
    conflicts = compare(rows, priority)
    for conflict in conflicts:
        conflict["receipts"] = sorted({parents[ref] for ref in conflict["evidence"] if parents[ref]})
    return conflicts


def resolve_inputs(session, plan, task, args, immutable_refs=()):
    from finance_multiagent.application.research.root_state import emit
    result = for_inputs(session, plan, [args, list(immutable_refs)])
    if not result:
        if "source_conflicts" in task.brief:
            task.brief = {k:v for k,v in task.brief.items() if k!="source_conflicts"}
        return args
    if task.brief.get("source_conflicts") != result:
        task.brief = {**task.brief, "source_conflicts":result}
        emit(session, plan.id, "task.source_conflict", {"task_id":str(task.id),"conflicts":result})
    require(all(c["selected"] for c in result), "source_conflict", "来源口径存在未解决差异，请补充证据或重绑输入")
    selected = {ref:c["selected"] for c in result for ref in c["evidence"]}
    receipts = {ref for c in result for ref in c["receipts"]}
    losers = {ref for ref, winner in selected.items() if ref != winner}
    require(not receipts.intersection(evidence.material_refs(args)) and
            not (receipts | losers).intersection(immutable_refs), "source_conflict",
            "请用选中的逐条证据替换包含冲突明细的回执或冻结材料")
    def choose(value, field=None):
        if isinstance(value, list):
            chosen = [choose(item) for item in value]
            if all(isinstance(v,str) for v in value) and losers.intersection(value):
                require(field in {"refs","input_refs","evidence_ids","evidence"}, "source_conflict",
                        "带位置含义的计算输入需要显式重绑")
                return list(dict.fromkeys(chosen))
            return chosen
        if isinstance(value, dict):
            # A receipt can include raw results. Rebinding only its ID would mislabel those values.
            require(not (set(value) & {"data","raw_result","value"} and losers.intersection(evidence.material_refs(value))),
                    "source_conflict", "已按优先级选取证据，请使用选定的逐条证据重新绑定聚合结果")
            return {k:choose(v,k) for k,v in value.items()}
        if isinstance(value,str):
            require(value in selected or not losers.intersection(evidence.material_refs(value)),
                    "source_conflict", "带来源说明的文本需要重新生成")
            return selected.get(value,value)
        return value
    return choose(args)
