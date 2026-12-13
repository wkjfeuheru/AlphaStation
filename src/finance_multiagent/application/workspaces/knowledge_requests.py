"""Application commands and queries; caller supplies request metadata and transaction."""
from typing import Literal
from uuid import UUID
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_multiagent.application.accounts.access import owned_plan as owned
from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.knowledge import FileBinding
from finance_multiagent.infrastructure.persistence.models.knowledge import KnowledgeAsset
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
from finance_multiagent.infrastructure.persistence.models.knowledge import StructuredMemory
from finance_multiagent.infrastructure.persistence.models.models import Connector
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.provenance import evidence
from finance_multiagent.application.sources.surface import CustomToolContract
from finance_multiagent.application.workspaces import knowledge_cleanup as cleanup
from finance_multiagent.application.research import memory as memory
from finance_multiagent.application.workspaces import knowledge as files
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import network_admin
from finance_multiagent.application.accounts.access import owned_workspace
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attachment(Body):
    file_id: str = Field(max_length=80)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Confirmation(Body):
    snapshot: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    confirmed: Literal[True]


class PreferenceWrite(Body):
    content: str = Field(min_length=1,max_length=1500)
    conditions: str = Field(default="",max_length=300)
    event_id: UUID
    expected_revision: int = Field(ge=0)
    archive_id: UUID | None = None


class ExperienceSearch(Body):
    query: str = Field(min_length=1,max_length=1500)


class ExperienceEdit(Body):
    event_id: UUID
    expected_revision: int = Field(gt=0)
    text: str = Field(min_length=1,max_length=1500)
    situation: str = Field(max_length=300)
    conditions: str = Field(max_length=300)
    action: str = Field(max_length=300)
    outcome: str = Field(max_length=300)
    valid_until: AwareDatetime | None = None


class Policy(Body):
    tool_contract: CustomToolContract | None = None
    source: str = Field(max_length=64)
    tool: str = Field(max_length=120)
    schema_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    basis: str = Field(min_length=8,max_length=200)
    expected_version: int = Field(ge=0)
    valid_until: AwareDatetime
    read: bool
    retention: Literal["response","excerpt","none"]
    retention_days: int = Field(ge=1,le=3650)
    backup_retention_until: AwareDatetime | None = None
    export: bool = False
    export_purposes: list[Literal["external_publication", "investment_decision"]] = Field(default_factory=list, max_length=2)
    knowledge: bool = False
    ttl_seconds: int = Field(default=0,ge=0,le=86400)
    provider: str | None = Field(default=None,max_length=160)
    origin: str | None = Field(default=None,max_length=160)


def workspace(s,ident):
    return owned_workspace(s,current_user(s),ident)


def persisted(session,value):
    session.commit()
    return value


def evidence_detail(evidence_id: str,s: Session=None):
    row = s.get(EvidenceItem,parse_id("ev",evidence_id))
    require(row,"not_found","证据不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    view = evidence.public_item(s,row)
    return evidence.read_item(s,row) if view["availability"]=="available" else view


def list_bindings(plan_id: str,s: Session=None):
    plan = owned(s,plan_id)
    rows = s.execute(select(FileBinding,File).join(File,File.id==FileBinding.file_id)
          .where(FileBinding.plan_id==plan.id).order_by(FileBinding.created_at.desc()).limit(100))
    return {"can_edit":file_editable(s,plan),"items":[files.binding_view(row,file) for row,file in rows]}


def file_editable(s,plan):
    actor=current_user(s)
    workspace=s.get(Workspace,plan.workspace_id)
    initiator=(plan.root_spec or {}).get("initiator_id") or (str(workspace.owner_id) if workspace else None)
    return bool(workspace and workspace.status=="active" and initiator==str(actor.id)
        and plan.runtime_version==2 and plan.execution_status in {"PENDING","WAITING"} and not plan.current_plan_run_id)


def _editable_plan(s,plan_id):
    plan = owned(s,plan_id,lock=True)
    require(file_editable(s,plan),
            "state_conflict","请在执行开始前调整附件，运行中的研究请通过补充要求变更")
    return plan


def calculation(calculation_id: str, result_version_id: str | None=None,s: Session=None):
    try:
        ident=UUID(calculation_id.removeprefix("calc_"))
    except ValueError:
        require(False,"not_found","计算记录不存在")
    from finance_multiagent.application.provenance.calculations import get_record
    row=get_record(s,ident)
    require(row,"not_found","计算记录不存在")
    plan=owned(s,encode_id("pl",row.plan_id))
    if result_version_id:
        from finance_multiagent.infrastructure.persistence.models.delivery import ResultVersion
        item=s.get(ResultVersion,parse_id("rv",result_version_id))
        require(item and item.plan_id==plan.id and any(
            claim.get("calculation") in {calculation_id,str(ident),f"calc_{ident}","calc_"+ident.hex}
            for claim in item.body.get("claims",[])), "not_found","该成果版本没有引用此计算")
    metadata=row.metadata_json
    refs=list(dict.fromkeys([*metadata.get("input_refs",[]),*metadata.get("provenance_ids",[])]))
    evidence.require_receipts(s, evidence.source_receipts(s, refs, plan.workspace_id))
    from finance_multiagent.application.delivery.results.service import read_evidence
    for ref in refs:
        if ref.startswith(("ev_","prv_")):
            read_evidence(s,plan,ref,include_value=False)
    return {"id":str(ident),"language":metadata.get("language"),"input_refs":refs,
            "environment":metadata.get("environment"),"input_fingerprint":metadata.get("input_fingerprint"),
            "parameters":metadata.get("parameters"),"assumptions":metadata.get("assumptions"),
            "code_ref":metadata.get("code_ref"),"output_refs":metadata.get("output_refs")}


def bind(plan_id: str,body: Attachment,s: Session=None):
    return persisted(s,files.attach(s,_editable_plan(s,plan_id),body.file_id,expected=body.sha256))


def unbind(plan_id: str,binding_id: str,s: Session=None):
    plan = _editable_plan(s,plan_id)
    row = s.get(FileBinding,parse_id("fb",binding_id),with_for_update=True)
    require(row and row.plan_id==plan.id,"not_found","附件关联不存在")
    files.detach(s,plan,row)
    s.commit()


def parse_file(plan_id: str,file_id: str,s: Session=None):
    plan = owned(s,plan_id,lock=True)
    row,items = files.parse(s,plan,file_id)
    return persisted(s,{"id":str(row.id),"status":row.status,"parser_version":row.parser_version,
                       "items":[evidence.public_item(s,item) for item in items]})


def assets(workspace_id: str,q: str="",include_archived: bool=False,s: Session=None):
    return {"items":files.search_assets(s,workspace(s,workspace_id).id,q,include_archived=include_archived)}


def promote(workspace_id: str,body: Attachment,s: Session=None):
    ws = workspace(s,workspace_id)
    return persisted(s,files.asset_view(*files.promote(s,ws.id,current_user(s).id,body.file_id,body.sha256)))


def _asset(s,asset_id,*,lock=False):
    row = s.get(KnowledgeAsset,parse_id("kb",asset_id),with_for_update=lock)
    require(row,"not_found","知识资产不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    return row,s.get(File,row.file_id,with_for_update=lock)


def archive(asset_id: str,s: Session=None):
    row,file = _asset(s,asset_id,lock=True)
    row.archived_at = row.archived_at or now()
    return persisted(s,files.asset_view(row,file))


def deletion_impact(asset_id: str,s: Session=None):
    _,file = _asset(s,asset_id)
    return cleanup.impact(s,file)


def job_view(row):
    return {"id":encode_id("del",row.id),"status":row.state,"progress":row.progress,"error":row.error}


def deletion(asset_id: str,body: Confirmation,s: Session=None):
    return persisted(s,job_view(cleanup.request_deletion(s,*_asset(s,asset_id,lock=True),body.snapshot)))


def _owned_job(s,job_id,*,lock=False):
    job = s.get(CleanupJob,parse_id("del",job_id),with_for_update=lock)
    require(job,"not_found","清理任务不存在")
    workspace(s,encode_id("ws",job.workspace_id))
    return job


def cleanup_detail(job_id: str,s: Session=None):
    return job_view(_owned_job(s,job_id))


def retry_cleanup(job_id: str,s: Session=None):
    row = _owned_job(s,job_id,lock=True)
    require(row.kind=="asset","permission_denied","授权到期任务由来源规则处理")
    if row.state in {"failed","blocked"}:
        file = s.get(File,row.target_id,with_for_update=True)
        require(file and file.sha256==row.progress["sha256"] and not cleanup.impact(s,file)["blocked"],
                "evidence_dependency","清理仍缺少可用版本或存在证据依赖")
        if row.progress["objects"]["upload"] == "pending":
            _, identity = cleanup.upload_directory(file)
            row.progress = {**row.progress, "upload_dir":identity}
        row.state,row.available_at,row.error,row.attempts = "pending",now(),None,0
    return persisted(s,job_view(row))


def source_policy(workspace_id: str,body: Policy,s: Session=None):
    ws,actor = workspace(s,workspace_id),current_user(s)
    require(network_admin(actor) or actor.id==LOCAL_USER_ID,"permission_denied","来源授权规则需由管理员登记")
    connector = s.scalar(select(Connector).where(Connector.name==body.source))
    require(connector,"not_found","来源连接器不存在")
    row = evidence.register(s,ws.id,connector,body.tool,body)
    record(s,workspace_id=ws.id,actor=actor,action="source.policy.register",target_type="source_usage_policy",
           target_id=row.id,detail={"source":row.source,"tool":row.tool,"version":row.version},request_id=None)
    return persisted(s,{"id":str(row.id),"version":row.version,"valid_until":row.valid_until})


def preference(row):
    return {"id":encode_id("mem",row.logical_id),"kind":"preference","revision":row.revision,
            "content":row.content["text"],"key":row.key,"value":row.content}


def get_preferences(workspace_id, s):
    ws = workspace(s,workspace_id)
    actor = current_user(s).id
    return {"items":[preference(row) for row in memory.preferences(s,ws.id,actor)],
            "keys":list(memory.keys.STANDARD)}


def archived_preferences(s):
    return {"items":[{"id":str(row.id),"content":row.content["text"]} for row in s.scalars(
        select(StructuredMemory).where(StructuredMemory.user_id==current_user(s).id,
            StructuredMemory.workspace_id.is_(None),StructuredMemory.current.is_(True)))]}


def save_preference(workspace_id,key,body,s):
    ws,actor = workspace(s,workspace_id),current_user(s)
    value={"text":body.content.strip(),"conditions":body.conditions,"origin":"manual","confirmed":True}
    if body.archive_id:
        archived=s.get(StructuredMemory,body.archive_id)
        require(archived and archived.user_id==actor.id and archived.current and archived.workspace_id is None
                and archived.content["text"]==value["text"],"not_found","历史偏好不存在或内容不匹配")
        value.update(archive_id=str(body.archive_id),origin="import")
    row=memory.write_preference(s,ws.id,actor.id,key,value,body.event_id,expected=body.expected_revision)
    return persisted(s,preference(row))


def delete_preference(workspace_id,key,revision,s):
    ws=workspace(s,workspace_id)
    rows=memory.preferences(s,ws.id,current_user(s).id,key)
    require(rows,"not_found","偏好不存在")
    delete_memory(encode_id("mem",rows[0].logical_id),revision,s)


def _memory_head(s,memory_id):
    logical = parse_id("mem",memory_id)
    actor = current_user(s)
    structured = s.scalar(select(StructuredMemory).where(StructuredMemory.logical_id==logical,
                                   StructuredMemory.workspace_id.is_not(None),StructuredMemory.current.is_(True)))
    if structured:
        workspace(s,encode_id("ws",structured.workspace_id))
        require(memory._generated_available(s,structured.candidate_id,actor.id),"not_found","记忆不可访问")
        return structured,None
    head = s.get(MemoryHead,logical)
    require(head,"not_found","记忆不存在")
    workspace(s,encode_id("ws",head.workspace_id))
    return None,head


def list_experiences(workspace_id,s):
    ws=workspace(s,workspace_id)
    rows=[]
    if not memory.allowed_workspace(ws.id):
        return {"items":[],"vector_status":"disabled"}
    values, unavailable = memory.list_vectors(s,ws.id)
    for head,item in values:
        rows.append({"id":encode_id("mem",head.logical_id),"revision":head.revision,
                     "kind":"experience","content":item["text"],"fields":memory.prompts.body(item),
                     "confidence":item.get("source",{}).get("confidence"),"assessment":item["assessment"]})
    return {"items":rows,"vector_status":"unavailable" if unavailable else "ok"}


def search_experiences(workspace_id,body,s):
    ws=workspace(s,workspace_id)
    require(memory.allowed_workspace(ws.id),"embedding_unavailable","当前工作区尚未启用经验检索")
    items=memory.semantic_lookup(ws.id,current_user(s).id,body.query)
    return {"items":[{**item,"id":encode_id("mem",UUID(item["id"]))} for item in items]}


def memory_detail(memory_id: str,s: Session=None):
    structured,head = _memory_head(s,memory_id)
    if structured:
        return preference(structured)
    require(memory.allowed_workspace(head.workspace_id),"not_found","经验不可访问")
    item = memory.vector_detail(s,head)
    require(item,"not_found","记忆已过期或未发布")
    return {"id":memory_id,"content":item["text"],"revision":head.revision,"kind":"experience","fields":memory.prompts.body(item),
            "assessment":item["assessment"],"source":item["source"],"valid_until":item["valid_until"]}


def delete_memory(memory_id: str, if_match: int = ..., s: Session=None):
    actor = current_user(s)
    logical = parse_id("mem", memory_id)
    memory.delete_memory(s, actor.id, logical, expected=if_match)
    record(s, workspace_id=None, actor=actor, action="memory.delete", target_type="memory",
           target_id=logical, detail={"revision": if_match}, request_id=None)
    s.commit()


def _memory_job(row):
    return {"id":str(row.id),"status":row.status,"memory_id":encode_id("mem",row.logical_id),"error":row.error}


def memory_status(job_id: UUID,s: Session=None):
    row = s.get(MemoryJob,job_id)
    require(row,"not_found","记忆写入任务不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    return _memory_job(row)


def edit_experience(workspace_id,memory_id,body,s):
    ws=workspace(s,workspace_id)
    _,head=_memory_head(s,memory_id)
    require(head and head.workspace_id==ws.id and memory.allowed_workspace(ws.id),"not_found","经验不存在")
    original=memory.vector_detail(s,head)
    require(original,"not_found","经验已失效")
    source={**original["source"],"user_event":str(body.event_id),"corrects_revision":body.expected_revision,
            "evidence_status":"user_provided","origin":"manual","confirmed":True,"confidence":None}
    from datetime import datetime
    expiry = original.get("valid_until")
    return persisted(s,_memory_job(memory.enqueue(s,workspace=ws.id,actor=current_user(s).id,
        source_event=body.event_id,kind="experience",content=body.model_dump(),source=source,
        logical=head.logical_id,expected=body.expected_revision,
        validity=body.valid_until or (datetime.fromisoformat(expiry) if expiry else None))))


def historical_notes(workspace_id: str,scope: Literal["workspace","agent_md"]="workspace",s: Session=None):
    from finance_multiagent.infrastructure.filesystem.legacy_memory import path_for
    from finance_multiagent.infrastructure.filesystem.legacy_memory import read
    from finance_multiagent.application.workspaces.legacy_notes import workspace_root
    ws = workspace(s,workspace_id)
    root = workspace_root(s,ws.id)
    if not path_for(root,scope).is_file():
        return {"scope":scope,"content":"","version":0}
    row = read(root=root,scope=scope)
    return {key:value for key,value in row.items() if key!="path"}



class CacheUpdate(Body):
    source: str = Field(max_length=64)
    tool: str = Field(max_length=120)
    expected_version: int = Field(ge=1)
    ttl_seconds: int = Field(ge=0, le=86400)


def _cache_workspace(s, workspace_id):
    ws, actor = workspace(s, workspace_id), current_user(s)
    require(network_admin(actor) or actor.id == LOCAL_USER_ID, "permission_denied", "需管理员配置数据缓存")
    return ws


def cache_settings(workspace_id, s):
    from finance_multiagent.application.sources.cache_policy import WINDOWS
    from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
    ws = _cache_workspace(s, workspace_id)
    rows = s.scalars(select(SourcePolicy).where(SourcePolicy.workspace_id == ws.id,
        SourcePolicy.source == "iwencai").distinct(SourcePolicy.tool)
        .order_by(SourcePolicy.tool, SourcePolicy.version.desc()))
    connector = s.scalar(select(Connector).where(Connector.name == "iwencai"))
    items = []
    for row in rows:
        if (not connector or not connector.enabled or row.tool not in connector.enabled_tools
                or not row.use["read"] or row.use["retention"] == "none" or row.valid_until <= now()
                or row.use["schema_hash"] != evidence.schema_hash(connector, row.tool)):
            continue
        from finance_multiagent.application.sources.cache_policy import supported
        if supported(row.tool):
            items.append({"source": row.source, "tool": row.tool, "version": row.version,
                          "ttl_seconds": row.use.get("ttl_seconds", 0), "valid_until": row.valid_until})
    return {"items": items, "windows": WINDOWS}


def update_cache(workspace_id, body, s):
    from finance_multiagent.application.sources.cache_policy import supported
    ws = _cache_workspace(s, workspace_id)
    current = evidence.latest(s, ws.id, body.source, body.tool)
    require(current and current.source == "iwencai" and supported(current.tool)
            and current.valid_until > now() and current.use["read"] and current.use["retention"] != "none",
            "source_authorization_required", "请先登记有效来源授权")
    policy = Policy.model_validate({**current.use, "source": current.source, "tool": current.tool,
        "basis": current.basis, "expected_version": body.expected_version,
        "valid_until": current.valid_until, "ttl_seconds": body.ttl_seconds})
    return source_policy(workspace_id, policy, s)
