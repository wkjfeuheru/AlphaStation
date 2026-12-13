"""Source rights, synchronous evidence publication and current-use checks."""
from datetime import timedelta
import os
import re
from uuid import UUID

from sqlalchemy import select, text

from finance_multiagent.application.provenance.locators import locates_content
from finance_multiagent.application.sources import iwencai
from finance_multiagent.application.sources.surface import connector_hash, classify_tool
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


def enabled():
    return os.getenv("FMA_S5_DATA_ENABLED") == "1"


def _policy_lock(session, workspace, source, tool):
    name = f"source_policy:{workspace}:{source}:{tool}"
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name,55211))"), {"name":name})


def latest(session, workspace, source, tool):
    return session.scalar(select(SourcePolicy).where(
        SourcePolicy.workspace_id==workspace, SourcePolicy.source==source, SourcePolicy.tool==tool)
        .order_by(SourcePolicy.version.desc()).limit(1))


def schema_hash(connector, tool):
    entry = next((entry for entry in connector.discovered_tools if entry.get("name")==tool), None)
    return digest(entry["input_schema"]) if entry and isinstance(entry.get("input_schema"),dict) else None


def register(session, workspace, connector, tool, values):
    _policy_lock(session, workspace, connector.name, tool)
    current = latest(session,workspace,connector.name,tool)
    version = current.version if current else 0
    require(values.expected_version == version, "stale_version", "来源授权版本已变化", {"version":version})
    actual = schema_hash(connector,tool)
    require(actual and values.schema_hash == actual, "contract_violation", "须先核验工具 Schema")
    require(values.valid_until > now(), "invalid_argument", "授权有效期必须晚于当前时间")
    require(values.retention in ({"excerpt", "response", "none"} if connector.name == "iwencai" and tool.startswith("search_") else {"response", "none"}), "invalid_argument", "来源类型与保存粒度不匹配")
    use = values.model_dump(mode="json", exclude={"valid_until", "basis", "expected_version", "tool_contract"})
    if values.tool_contract is not None:
        require(connector.name != "iwencai" and connector.transport != "internal",
                "invalid_argument", "内置工具的执行契约不能通过来源授权覆盖")
        use.update(tool_contract=values.tool_contract.model_dump(mode="json"), connector_hash=connector_hash(connector))
    row = SourcePolicy(id=new_uuid(),workspace_id=workspace,source=connector.name,tool=tool,
        version=version+1,basis=values.basis,created_at=now(),valid_until=values.valid_until,
        use=use)
    session.add(row)
    session.flush()
    # Serialize with publication under the source lock. Regranting never extends a stored deadline.
    session.execute(text("""
        UPDATE provenance_access AS a SET expires_at = least(a.expires_at, :until,
            r.created_at + make_interval(days => :days))
        FROM provenance_records r, source_usage_policies saved
        WHERE a.provenance_id=r.id AND a.policy_id=saved.id AND a.state='available'
          AND saved.workspace_id=:workspace AND saved.source=:source AND saved.tool=:tool
          AND a.expires_at > least(:until, r.created_at + make_interval(days => :days))
    """), {"until": row.created_at if values.retention == "none" else values.valid_until,
           "days": values.retention_days, "workspace": workspace, "source": connector.name, "tool": tool})
    return row


def authorize(session, connector, tool, workspace):
    iwencai.require_active(connector.name)
    if connector.transport == "internal":
        return None
    require(enabled(), "source_authorization_required", "外部研究数据接入未启用")
    policy = latest(session,workspace,connector.name,tool)
    require(policy and policy.valid_until>now() and policy.use["read"] and policy.use["retention"]!="none",
            "source_authorization_required", "未核验本次研究的来源读取与证据留存授权")
    require(policy.use["schema_hash"] == schema_hash(connector,tool), "source_authorization_required",
            "工具契约已变化，来源授权待核验")
    if connector.name == "iwencai":
        require(tool in iwencai.TOOLS, "capability_unavailable", "问财工具尚未准入")
    else:
        require(policy.use.get("connector_hash") == connector_hash(connector), "source_authorization_required",
                "自定义连接器未审核或已变化，请重新登记工作区工具契约")
        view = classify_tool(connector.name, tool, policy=policy)
        require(view.read_only and "direct" in view.caller_modes, "capability_unavailable",
                "自定义 MCP 工具须登记为只读查询")
    return policy


def release_check(session, connector, tool, workspace, original):
    _policy_lock(session,workspace,connector.name,tool)
    session.refresh(connector)
    require(connector.enabled and tool in connector.enabled_tools,
            "source_authorization_required","连接器或工具已撤权")
    current = authorize(session,connector,tool,workspace)
    require(current and current.id==original.id, "source_authorization_required", "调用期间来源授权已变化")


def capture(source, tool, raw, policy):
    if source == "iwencai":
        return iwencai.capture(tool, raw, policy.use["retention"])
    return raw, None


def publish(session, parent, workspace, plan, policy, result, *, expires_at=None):
    ident = decode_id("prv",parent)
    expires = min(expires_at or policy.valid_until, policy.valid_until,now()+timedelta(days=policy.use["retention_days"]))
    session.add(ProvenanceAccess(provenance_id=ident,policy_id=policy.id,workspace_id=workspace,
                                 expires_at=expires,state="available"))
    refs = []
    for index,item in enumerate(result.items if result else []):
        row = EvidenceItem(id=new_uuid(),workspace_id=workspace,plan_id=plan,provenance_id=ident,
                           file_id=None,processing_id=None,ordinal=index,
                           metadata_json={**item,"registered_origin":policy.use.get("origin"),"provider":policy.use.get("provider"),"origin":item.get("origin") or policy.use.get("origin"),
                                          "channel":policy.source,"tool":policy.tool,"upstream":result.upstream,
                                          "policy_version":policy.version},
                           created_at=now())
        session.add(row)
        refs.append(encode_id("ev",row.id))
    session.flush()
    return refs


def refs_for(session, provenance_id, *, limit=1000):
    return [encode_id("ev",i) for i in session.scalars(select(EvidenceItem.id).where(
        EvidenceItem.provenance_id==provenance_id).order_by(EvidenceItem.ordinal).limit(limit))]


def access_state(session, provenance_id, action="read"):
    access = session.get(ProvenanceAccess,provenance_id,populate_existing=True)
    if not isinstance(access,ProvenanceAccess):
        return "legacy"
    if access.state!="available" or access.expires_at<=now():
        return "expired"
    saved = session.get(SourcePolicy,access.policy_id)
    current = latest(session,access.workspace_id,saved.source,saved.tool)
    if not current or current.valid_until<=now() or not current.use["read"]:
        return "restricted"
    if current.use["retention"]!=saved.use["retention"] or current.created_at > now():
        return "restricted"
    if current.use["retention_days"] < saved.use["retention_days"]:
        from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
        row = session.get(ProvenanceRecord,provenance_id)
        if row is None or row.created_at+timedelta(days=current.use["retention_days"])<=now():
            return "expired"
    if action!="read" and not (current.use.get(action) and saved.use.get(action)):
        return "restricted"
    return "available"


def require_access(session, provenance_id, action="read"):
    state = access_state(session,provenance_id,action)
    require(state=="available" or (state=="legacy" and action=="read"), "source_authorization_required",
            "当前来源授权不允许此操作", {"availability":state})


def require_receipts(session,public_ids):
    for public in public_ids:
        require_access(session,decode_id("prv",public))


PUBLIC_MATERIAL = re.compile(r"(?<![a-zA-Z0-9_])(?:prv|art|ev)_[0-9a-f]{32}(?![a-zA-Z0-9_])")


def material_refs(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from material_refs(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from material_refs(child)
    elif isinstance(value, str):
        yield from PUBLIC_MATERIAL.findall(value)


def _artifact_inputs(session, artifact):
    from finance_multiagent.infrastructure.persistence.models.knowledge import CalculationRecord
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution

    parts = artifact.logical_id.split("/")
    if len(parts) >= 3 and parts[1] == "workspace":
        from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
        calls = session.scalars(select(WorkspaceToolCall).where(
            WorkspaceToolCall.workspace_id == artifact.workspace_id,
            WorkspaceToolCall.result.contains({"artifact_refs": [{"artifact_id": encode_id("art", artifact.id)}]})))
        return sorted({ref for call in calls for ref in call.state.get("receipts", [])})
    if parts[0] == "provenance" and len(parts) == 2:
        return [encode_id("prv", UUID(parts[1]))]
    if (len(parts) == 3 and parts[1] == "review") or parts[0] == "delivery-export":
        from finance_multiagent.infrastructure.persistence.models.delivery import DeliveryRecord
        from finance_multiagent.infrastructure.persistence.models.delivery import Export
        from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
        if parts[0] == "delivery-export":
            version = session.scalar(select(ResultVersion).join(DeliveryRecord,
                DeliveryRecord.result_version_id == ResultVersion.id).join(Export, Export.delivery_id == DeliveryRecord.id)
                .where(Export.artifact_id == artifact.id))
        else:
            version = session.get(ResultVersion, UUID(parts[2]))
        require(version and version.workspace_id == artifact.workspace_id and version.plan_id == artifact.plan_id,
                "source_authorization_required", "无法核验成果材料的版本")
        return list(material_refs(version.body))
    if len(parts) != 4 or parts[1] != "sandbox":
        from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
        from finance_multiagent.infrastructure.persistence.models.models import TaskRun
        if artifact.task_run_id:
            run = session.get(TaskRun, artifact.task_run_id)
        elif artifact.plan_run_id:
            run = session.get(PlanRun, artifact.plan_run_id)
        else:
            return []
        require(run and run.workspace_id == artifact.workspace_id, "source_authorization_required", "产物缺少执行记录")
        if len(parts) == 3 and parts[1] == "agent-result":
            require(run.id.hex == parts[2] and run.plan_id == artifact.plan_id,
                    "source_authorization_required", "子任务结果快照归属不匹配")
            return [*material_refs(run.output_ports), *material_refs(run.resolved_inputs), *_run_receipts(session, run)]
        return [*material_refs(run.resolved_inputs), *_run_receipts(session, run)]
    ident = UUID(parts[2])
    calc = session.get(CalculationRecord, ident)
    if calc and calc.workspace_id == artifact.workspace_id and calc.plan_id == artifact.plan_id:
        return [*calc.metadata_json["input_refs"], *calc.metadata_json["provenance_ids"]]
    # Source code can be published before a calculation produces output.
    stage = session.get(SandboxExecution, ident) if parts[-1] == "source" else None
    require(stage and stage.workspace_id == artifact.workspace_id and stage.plan_id == artifact.plan_id
            and stage.source_ref.get("artifact_id") == encode_id("art", artifact.id),
            "source_authorization_required", "沙箱产物缺少可核验的计算记录")
    return stage.configuration["input_refs"]


def source_receipts(session, refs, workspace=None):
    """Resolve frozen ev/art references, including calculation records written before flattening."""
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.models import File
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord

    pending = [(ref, False) for ref in refs]
    visited, active, receipts = set(), set(), set()
    while pending:
        ref, leaving = pending.pop()
        if leaving:
            active.remove(ref)
            visited.add(ref)
            continue
        if ref in visited:
            continue
        require(ref not in active, "source_authorization_required", "材料依赖存在循环")
        kind = ref.split("_", 1)[0]
        model = {"art": Artifact, "ev": EvidenceItem, "prv": ProvenanceRecord, "file": File}.get(kind)
        require(model, "source_authorization_required", "无法识别材料来源")
        try:
            row = session.get(model, decode_id(kind, ref))
            require(row and (workspace is None or row.workspace_id == workspace),
                    "source_authorization_required", "无法核验材料的工作区或来源")
            children = []
            if kind == "file":
                from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
                children = sorted({child for call in session.scalars(select(WorkspaceToolCall).where(
                    WorkspaceToolCall.workspace_id == row.workspace_id,
                    WorkspaceToolCall.result.contains({"file_ids": [ref]}))) for child in call.state.get("receipts", [])})
            if kind == "art":
                children = _artifact_inputs(session, row)
            elif kind == "ev" and row.provenance_id:
                children = [encode_id("prv", row.provenance_id)]
            elif kind == "prv":
                receipts.add(ref)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise DomainError("source_authorization_required", "无法核验完整来源链") from exc
        active.add(ref)
        pending.append((ref, True))
        pending.extend((child, False) for child in children)
    return sorted(receipts)


def require_artifact_access(session, artifact, action="read"):
    refs = _artifact_inputs(session, artifact)
    for ref in source_receipts(session, refs, artifact.workspace_id):
        require_access(session, decode_id("prv", ref), action)


def redact_result(session, value, *, dependencies=(), workspace=None):
    # A summary or another sibling may repeat a restricted nested input.
    if value is None:
        return None
    refs = set(material_refs(value))
    refs.update(material_refs(dependencies))
    try:
        require_receipts(session, source_receipts(session, refs, workspace))
    except DomainError as error:
        return {"availability": (error.details or {}).get("availability", "restricted"),
                "provenance_ids": sorted(ref for ref in refs if ref.startswith("prv_")),
                "missing": ["部分来源受当前授权限制"]}
    return value


def _run_receipts(session, run):
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    owner = ProvenanceRecord.task_run_id if isinstance(run, TaskRun) else ProvenanceRecord.plan_run_id
    refs = {encode_id("prv", ident) for ident in session.scalars(select(ProvenanceRecord.id).where(owner == run.id))}
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    refs.update(ref for call in session.scalars(select(WorkspaceToolCall).where(
        WorkspaceToolCall.workspace_id == run.workspace_id, WorkspaceToolCall.state["run_id"].astext == str(run.id)))
        for ref in call.state.get("receipts", []))
    return sorted(refs)


def run_content(session, run, value):
    if value is None:
        return None
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    dependencies = [run.resolved_inputs, run.output_ports, _run_receipts(session, run)]
    if isinstance(run, PlanRun):
        # A planner may paraphrase a branch without repeating its citation in its own output.
        children = select(TaskRun.id).where(TaskRun.plan_run_id == run.id)
        for inputs, outputs in session.execute(select(TaskRun.resolved_inputs, TaskRun.output_ports)
                                               .where(TaskRun.plan_run_id == run.id)):
            dependencies.extend(material_refs((inputs, outputs)))
        dependencies.extend(encode_id("prv", ident) for ident in session.scalars(
            select(ProvenanceRecord.id).where(ProvenanceRecord.task_run_id.in_(children))))
    return redact_result(session, value, dependencies=dependencies, workspace=run.workspace_id)


def public_item(session, item):
    state = access_state(session,item.provenance_id) if item.provenance_id else "available"
    base = {"id":encode_id("ev",item.id),"availability":state,
            "file_id":encode_id("file",item.file_id) if item.file_id else None,
            "provenance_id":encode_id("prv",item.provenance_id) if item.provenance_id else None}
    if state!="available":
        return {**base,"limitations":["当前授权限制证据复核"]}
    view = {**base, **item.metadata_json}
    if view.get("kind") == "document" and not locates_content(view.get("locator")):
        view["missing"] = list(dict.fromkeys([*view.get("missing", []), "locator"]))
    return view


def read_item(session,item):
    result = public_item(session,item)
    require(result["availability"]=="available","source_authorization_required","证据目前不可复核")
    if item.provenance_id and result.get("kind") in {"data","filing_index"}:
        from finance_multiagent.application.sources.service import read_provenance_result
        from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
        parent = session.get(ProvenanceRecord,item.provenance_id)
        raw = read_provenance_result(session,parent)
        pointer = result.get("locator", {}).get("json_pointer")
        if pointer:
            value = iwencai.resolve_pointer(raw, pointer)
        else:
            rows = raw.get("items", [])
            require(0 <= item.ordinal < len(rows), "provenance_incomplete", "证据行不存在")
            value = rows[item.ordinal]
        require(digest(value) == result["content_hash"], "provenance_incomplete", "结构化证据与原始响应不一致")
        result["value"] = value
        if pointer and parent.source == "iwencai":
            from finance_multiagent.application.sources import financial_facts
            if (parent.tool or "").split("::")[-1] in financial_facts.TOOLS:
                cells = financial_facts.cells(value, financial_facts.columns(raw), pointer)
                require(result.get("financial_facts", cells) == cells, "provenance_incomplete", "金融字段与冻结证据不一致")
                result["financial_facts"] = cells
    elif result.get("kind")=="file":
        result["value"]=result.get("cells",result.get("raw_value"))
    return result
