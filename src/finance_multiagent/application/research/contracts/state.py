"""Commit user requirements at root execution boundaries and enforce completion."""
from finance_multiagent.application.compat.profiles import profile_for_plan
from copy import deepcopy
import json

from sqlalchemy import select

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.errors import require
from finance_multiagent.infrastructure.persistence.models.planning import Supplement
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.operations.model_budget import ModelBudget
from finance_multiagent.application.research import root_state as root
from finance_multiagent.shared.serialization import digest
from finance_multiagent.application.research.contracts import extraction
from finance_multiagent.application.research.contracts.model import empty_contract, fingerprint
from finance_multiagent.application.research.contracts.validation import evaluate

WAIT_REASONS = {"constraint_clarification", "constraint_unavailable", "constraint_pending", "constraint_blocked"}


def view(plan):
    return deepcopy((getattr(plan, "orchestration", None) or {}).get("research_contract"))


def stamp(plan):
    contract = view(plan)
    return {"revision": contract["revision"], "hash": contract["hash"]} if contract else None


def checkpoint_key(namespace, plan):
    contract = view(plan)
    return namespace + ":constraints:" + contract["hash"] if contract and contract["revision"] else namespace


def _sources(session, plan, contract):
    sources = {}
    if not contract.get("initialized"):
        sources["request"] = plan.orchestration.get("constraint_revision_request", plan.inputs["question"])
        # Existing execution controls are not a second source of business requirements.
        controls = {"no_code", "source_ids", "fresh", "required_memory_refs", "coverage", "delivery_purpose",
                    "delivery_formats", "automatic_review_cycles"}
        explicit = {k: v for k, v in plan.orchestration.get("constraints", {}).items() if k not in controls}
        if explicit:
            sources["structured_request"] = json.dumps(explicit, ensure_ascii=False)
    rows = list(session.scalars(select(Supplement).where(Supplement.plan_id == plan.id,
        Supplement.status.in_(["received", "applied"])).order_by(Supplement.created_at, Supplement.id)))
    processed = set(contract.get("processed_sources", []))
    for row in rows:
        key = "supplement:" + str(row.id)
        if key not in processed:
            sources[key] = row.content
    return sources, rows


def prepare(owner):
    """Model I/O happens between transactions; the root lease fences the commit."""
    with session_factory()() as session:
        plan, _ = root.guard(session, owner)
        if plan.pause_requested:
            root.wait(session, owner, "paused")
            session.commit()
            return False
        if plan.orchestration is None:
            return True
        contract = view(plan) or empty_contract()
        sources, rows = _sources(session, plan, contract)
        if not sources:
            return contract["status"] == "ready"
        base = digest(contract)
        version, workspace = plan.plan_version, plan.workspace_id
        session.rollback()
    try:
        candidate = extraction.extract(sources, contract,
            budget=ModelBudget(workspace, "constraint_extractor", plan_id=owner["plan_id"]))
        failure = None
    except DomainError as exc:
        if exc.code not in WAIT_REASONS | {"context_overflow"}:
            raise
        candidate, failure = None, exc
    with session_factory()() as session:
        plan, run = root.guard(session, owner)
        if plan.pause_requested:
            root.wait(session, owner, "paused")
            session.commit()
            return False
        current = view(plan) or empty_contract()
        require(plan.plan_version == version and digest(current) == base,
                "stale_execution", "约束提取期间研究版本已变更")
        live_sources, rows = _sources(session, plan, current)
        # New inputs arriving during inference must be considered before committing a batch.
        if live_sources != sources:
            root.wait(session, owner, "constraint_pending")
            root.resume(session, plan.id)
            session.commit()
            return False
        if failure:
            current.update(status="clarify" if failure.code == "constraint_clarification" else "unavailable",
                ambiguities=(failure.details or {}).get("questions") or [failure.message])
            plan.orchestration = {**plan.orchestration, "research_contract": current,
                                  "wait": {"reason": failure.code}}
            root.emit(session, plan.id, "constraints.waiting", {"reason": failure.code, "questions": current["ambiguities"]})
            root.wait(session, owner, failure.code)
            session.commit()
            return False
        candidate.update(initialized=True, processed_sources=list(dict.fromkeys(
            [*current.get("processed_sources", []), *sources])), extractor_version=extraction.VERSION)
        old_items = {item["id"]: item for item in current["exact_constraints"]}
        for item in candidate["exact_constraints"]:
            if item != old_items.get(item["id"]):
                item["source_plan_id"] = str(plan.id)
                item["source_hash"] = digest(sources[item["source_id"]])
        candidate["hash"] = fingerprint(candidate)
        candidate["revision"] = current["revision"] + int(candidate["hash"] != current["hash"])
        candidate["source_revisions"] = {**current.get("source_revisions", {}),
                                         **{key: candidate["revision"] for key in sources}}
        candidate.pop("last_validation", None)
        changed = candidate["hash"] != current["hash"]
        received = [row for row in rows if row.status == "received" and "supplement:" + str(row.id) in sources]
        if changed or received:
            plan.plan_version += 1
            run.expected_plan_version = plan.plan_version
        state = {**plan.orchestration, "research_contract": candidate}
        if received:
            from finance_multiagent.application.workspaces.knowledge import attach
            for row in received:
                for file in row.file_refs:
                    attach(session, plan, file["file_id"], expected=file["sha256"])
                row.status, row.applied_plan_version = "applied", plan.plan_version
                root.emit(session, plan.id, "supplement.applied", {"supplement_id": str(row.id), "plan_version": plan.plan_version})
            state.update(context=[*state.get("context", []), *[row.content for row in received]], clarification_ids=[],
                         phase=state.get("phase", 1) + 1)
            if state.get("routing") == "clarify" or profile_for_plan(plan).planning == "off":
                state["routing"] = "pending"
        if (state.get("wait") or {}).get("reason") in WAIT_REASONS:
            state["wait"] = None
        plan.orchestration = state
        # A restored checkpoint must see the newly committed requirement set before answering.
        if changed:
            run.checkpoint_id = None
        run.resolved_inputs = {**(run.resolved_inputs or {}), "research_contract": stamp(plan)}
        root.emit(session, plan.id, "constraints.updated", {"revision": candidate["revision"],
            "hash": candidate["hash"], "plan_version": plan.plan_version, "source_ids": list(sources),
            "before": current["exact_constraints"], "after": candidate["exact_constraints"]})
        session.commit()
        return True


def checks(session, plan, body, *, sources=None):
    contract = view(plan)
    if contract is None:
        return [{"constraint_id": "contract", "status": "unverified", "reason": "研究条件尚未初始化"}]
    if sources is None:
        from finance_multiagent.application.delivery.results.service import read_evidence
        sources = {}
        for binding in body.get("constraint_bindings", []):
            ref = binding["evidence_ref"]
            if ref not in sources:
                try:
                    sources[ref] = read_evidence(session, plan, ref)
                except DomainError:
                    continue
    return evaluate(contract, body, sources)


def require_completion(session, plan, outputs):
    if plan.orchestration is None:
        return
    contract = view(plan)
    require(contract and contract["status"] == "ready", "constraint_pending", "研究条件尚未准备完成")
    from finance_multiagent.infrastructure.persistence.models.planning import Supplement
    require(not session.scalar(select(Supplement.id).where(Supplement.plan_id == plan.id,
        Supplement.status == "received").limit(1)), "constraint_pending", "仍有未应用的补充要求")
    body = outputs.get("structured_result") or outputs.get("candidate") or outputs
    if outputs.get("result_version_id"):
        from finance_multiagent.shared.ids import decode_id
        from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
        result = session.get(ResultVersion, decode_id("rv", outputs["result_version_id"]))
        require(result and result.plan_id == plan.id, "constraint_blocked", "缺少本研究的候选结果")
        body = result.body
    if any(t["kind"] == "last_closed_session" for t in contract.get("time_requirements", [])):
        from finance_multiagent.application.sources.measurements import latest_close_dates, TICKER, dates
        closes = latest_close_dates(session, plan)
        reported = dates(str(body.get("summary", "")))
        symbols = set(TICKER.findall(plan.inputs["question"]))
        require(closes and symbols <= {k[:6] for k in closes} and set(closes.values()) <= reported,
                "constraint_clarification", "无法核实最近交易日收盘行情，请明确交易日期")
    outcomes = checks(session, plan, body)
    contract["last_validation"] = {"revision": contract["revision"], "hash": contract["hash"], "checks": outcomes}
    plan.orchestration = {**plan.orchestration, "research_contract": contract}
    require(all(row["status"] == "passed" for row in outcomes), "constraint_blocked", "关键研究条件未通过验收",
            {"checks": outcomes})


def ensure_supplements_prepared(plan, ids):
    processed = set((view(plan) or {}).get("processed_sources", []))
    require(all("supplement:" + str(ref) in processed for ref in ids), "constraint_pending",
            "新增补充要求将在下一执行边界提取条件后应用")
