"""Authenticated S5 evidence, files, source policy and memory resources."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_multiagent.api.deps import db_session
from finance_multiagent.api.planning import owned
from finance_multiagent.db.knowledge import CalculationRecord, CleanupJob, EvidenceItem, FileBinding, KnowledgeAsset, MemoryHead, MemoryJob, StructuredMemory
from finance_multiagent.db.models import Connector, File, Workspace
from ..core.ids import LOCAL_USER_ID, encode_id
from finance_multiagent.provenance import evidence
from finance_multiagent.knowledge import knowledge_cleanup as cleanup, research_memory as memory
from finance_multiagent.workspace import research_files as files
from finance_multiagent.services.access import current_user, network_admin, owned_workspace, parse_id
from finance_multiagent.services.audit import record
from ..core.clock import now
from finance_multiagent.services.task_graph import require

router = APIRouter(prefix="/api/v1")
DB = Depends(db_session)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attachment(Body):
    file_id: str = Field(max_length=80)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Confirmation(Body):
    snapshot: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    confirmed: Literal[True]


class MemoryWrite(Body):
    content: str = Field(min_length=1,max_length=1500)
    event_id: UUID


class Correction(MemoryWrite):
    expected_revision: int = Field(gt=0)
    valid_until: AwareDatetime | None = None


class Experience(MemoryWrite):
    kind: Literal["experience","method","conclusion","failure"]
    valid_until: AwareDatetime | None = None


class Policy(Body):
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


@router.get("/evidence/{evidence_id}")
def evidence_detail(evidence_id: str,s: Session=DB):
    row = s.get(EvidenceItem,parse_id("ev",evidence_id))
    require(row,"not_found","证据不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    view = evidence.public_item(s,row)
    return evidence.read_item(s,row) if view["availability"]=="available" else view


@router.get("/plans/{plan_id}/files")
def list_bindings(plan_id: str,s: Session=DB):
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


@router.get("/calculations/{calculation_id}")
def calculation(calculation_id: str, result_version_id: str | None=None,s: Session=DB):
    try:
        ident=UUID(calculation_id.removeprefix("calc_"))
    except ValueError:
        require(False,"not_found","计算记录不存在")
    row=s.get(CalculationRecord,ident)
    require(row,"not_found","计算记录不存在")
    plan=owned(s,encode_id("pl",row.plan_id))
    if result_version_id:
        from finance_multiagent.db.delivery import ResultVersion
        item=s.get(ResultVersion,parse_id("rv",result_version_id))
        require(item and item.plan_id==plan.id and any(
            claim.get("calculation") in {calculation_id,str(ident),f"calc_{ident}","calc_"+ident.hex}
            for claim in item.body.get("claims",[])), "not_found","该成果版本没有引用此计算")
    metadata=row.metadata_json
    refs=list(dict.fromkeys([*metadata.get("input_refs",[]),*metadata.get("provenance_ids",[])]))
    evidence.require_receipts(s, evidence.source_receipts(s, refs, plan.workspace_id))
    from finance_multiagent.services.result_delivery import read_evidence
    for ref in refs:
        if ref.startswith(("ev_","prv_")):
            read_evidence(s,plan,ref,include_value=False)
    return {"id":str(ident),"language":metadata.get("language"),"input_refs":refs,
            "environment":metadata.get("environment"),"input_fingerprint":metadata.get("input_fingerprint"),
            "parameters":metadata.get("parameters"),"assumptions":metadata.get("assumptions"),
            "code_ref":metadata.get("code_ref"),"output_refs":metadata.get("output_refs")}


@router.post("/plans/{plan_id}/file-bindings",status_code=201)
def bind(plan_id: str,body: Attachment,s: Session=DB):
    return persisted(s,files.attach(s,_editable_plan(s,plan_id),body.file_id,expected=body.sha256))


@router.delete("/plans/{plan_id}/file-bindings/{binding_id}",status_code=204)
def unbind(plan_id: str,binding_id: str,s: Session=DB):
    plan = _editable_plan(s,plan_id)
    row = s.get(FileBinding,parse_id("fb",binding_id),with_for_update=True)
    require(row and row.plan_id==plan.id,"not_found","附件关联不存在")
    files.detach(s,plan,row)
    s.commit()


@router.post("/plans/{plan_id}/files/{file_id}/parse")
def parse_file(plan_id: str,file_id: str,s: Session=DB):
    plan = owned(s,plan_id,lock=True)
    row,items = files.parse(s,plan,file_id)
    return persisted(s,{"id":str(row.id),"status":row.status,"parser_version":row.parser_version,
                       "items":[evidence.public_item(s,item) for item in items]})


@router.get("/workspaces/{workspace_id}/knowledge-assets")
def assets(workspace_id: str,q: str="",include_archived: bool=False,s: Session=DB):
    return {"items":files.search_assets(s,workspace(s,workspace_id).id,q,include_archived=include_archived)}


@router.post("/workspaces/{workspace_id}/knowledge-assets",status_code=201)
def promote(workspace_id: str,body: Attachment,s: Session=DB):
    ws = workspace(s,workspace_id)
    return persisted(s,files.asset_view(*files.promote(s,ws.id,current_user(s).id,body.file_id,body.sha256)))


def _asset(s,asset_id,*,lock=False):
    row = s.get(KnowledgeAsset,parse_id("kb",asset_id),with_for_update=lock)
    require(row,"not_found","知识资产不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    return row,s.get(File,row.file_id,with_for_update=lock)


@router.post("/knowledge-assets/{asset_id}/archive")
def archive(asset_id: str,s: Session=DB):
    row,file = _asset(s,asset_id,lock=True)
    row.archived_at = row.archived_at or now()
    return persisted(s,files.asset_view(row,file))


@router.get("/knowledge-assets/{asset_id}/deletion-impact")
def deletion_impact(asset_id: str,s: Session=DB):
    _,file = _asset(s,asset_id)
    return cleanup.impact(s,file)


def job_view(row):
    return {"id":encode_id("del",row.id),"status":row.state,"progress":row.progress,"error":row.error}


@router.post("/knowledge-assets/{asset_id}/deletion-jobs",status_code=202)
def deletion(asset_id: str,body: Confirmation,s: Session=DB):
    return persisted(s,job_view(cleanup.request_deletion(s,*_asset(s,asset_id,lock=True),body.snapshot)))


def _owned_job(s,job_id,*,lock=False):
    job = s.get(CleanupJob,parse_id("del",job_id),with_for_update=lock)
    require(job,"not_found","清理任务不存在")
    workspace(s,encode_id("ws",job.workspace_id))
    return job


@router.get("/deletion-jobs/{job_id}")
def cleanup_detail(job_id: str,s: Session=DB):
    return job_view(_owned_job(s,job_id))


@router.post("/deletion-jobs/{job_id}/retry",status_code=202)
def retry_cleanup(job_id: str,s: Session=DB):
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


@router.post("/workspaces/{workspace_id}/source-usage-policies",status_code=201)
def source_policy(workspace_id: str,body: Policy,s: Session=DB):
    ws,actor = workspace(s,workspace_id),current_user(s)
    require(network_admin(actor) or actor.id==LOCAL_USER_ID,"permission_denied","来源授权规则需由管理员登记")
    connector = s.scalar(select(Connector).where(Connector.name==body.source))
    require(connector,"not_found","来源连接器不存在")
    row = evidence.register(s,ws.id,connector,body.tool,body)
    record(s,workspace_id=ws.id,actor=actor,action="source.policy.register",target_type="source_usage_policy",
           target_id=row.id,detail={"source":row.source,"tool":row.tool,"version":row.version},request_id=None)
    return persisted(s,{"id":str(row.id),"version":row.version,"valid_until":row.valid_until})


def preference(row):
    return {"id":encode_id("mem",row.logical_id),"kind":"preference","revision":row.revision,"content":row.content["text"]}


@router.get("/settings/preferences")
def get_preferences(s: Session=DB):
    return {"items":[preference(row) for row in memory.preferences(s,current_user(s).id)]}


@router.patch("/settings/preferences")
def save_preference(body: MemoryWrite,s: Session=DB):
    return persisted(s,preference(memory.write_preference(s,current_user(s).id,body.content,body.event_id)))


def _memory_head(s,memory_id):
    logical = parse_id("mem",memory_id)
    actor = current_user(s)
    structured = s.scalar(select(StructuredMemory).where(StructuredMemory.logical_id==logical,
                                   StructuredMemory.user_id==actor.id,StructuredMemory.current.is_(True)))
    if structured:
        return structured,None
    head = s.get(MemoryHead,logical)
    require(head,"not_found","记忆不存在")
    workspace(s,encode_id("ws",head.workspace_id))
    return None,head


@router.get("/memories")
def list_memories(workspace_id: str | None=None,s: Session=DB):
    rows = [preference(i) for i in memory.preferences(s,current_user(s).id)]
    unavailable = False
    if workspace_id:
        values, unavailable = memory.list_vectors(s, workspace(s,workspace_id).id)
        for head,item in values:
            rows.append({"id":encode_id("mem",head.logical_id),"revision":head.revision,
                         "kind":item["kind"],"content":item["text"],"assessment":item["assessment"]})
    return {"items":rows, "vector_status": "unavailable" if unavailable else "ok"}


@router.get("/memories/{memory_id}")
def memory_detail(memory_id: str,s: Session=DB):
    structured,head = _memory_head(s,memory_id)
    if structured:
        return preference(structured)
    item = memory.vector_detail(s,head)
    require(item,"not_found","记忆已过期或未发布")
    return {"id":memory_id,"content":item["text"],"revision":head.revision,"kind":item["kind"],
            "assessment":item["assessment"],"source":item["source"],"valid_until":item["valid_until"]}


def _memory_job(row):
    return {"id":str(row.id),"status":row.status,"memory_id":encode_id("mem",row.logical_id),"error":row.error}


@router.post("/workspaces/{workspace_id}/memory-jobs",status_code=202)
def experience(workspace_id: str,body: Experience,s: Session=DB):
    return persisted(s,_memory_job(memory.enqueue(s,workspace=workspace(s,workspace_id).id,actor=current_user(s).id,
         source_event=body.event_id,kind=body.kind,content=body.content,validity=body.valid_until,
         source={"user_event":str(body.event_id)})))


@router.get("/memory-jobs/{job_id}")
def memory_status(job_id: UUID,s: Session=DB):
    row = s.get(MemoryJob,job_id)
    require(row,"not_found","记忆写入任务不存在")
    workspace(s,encode_id("ws",row.workspace_id))
    return _memory_job(row)


@router.post("/memories/{memory_id}/corrections",status_code=202)
def correct(memory_id: str,body: Correction,s: Session=DB):
    actor = current_user(s)
    structured,head = _memory_head(s,memory_id)
    if structured:
        row = memory.write_preference(s,actor.id,body.content,body.event_id,logical_id=structured.logical_id,
                                      expected=body.expected_revision)
        return persisted(s,{**preference(row),"status":"published"})
    original = memory.vector_detail(s,head)
    category = original["kind"] if original else "correction"
    return persisted(s,_memory_job(memory.enqueue(s,workspace=head.workspace_id,actor=actor.id,source_event=body.event_id,
        kind=category,content=body.content,source={"user_event":str(body.event_id),"corrects_revision":body.expected_revision},
        logical=head.logical_id,expected=body.expected_revision,validity=body.valid_until)))


@router.get("/workspaces/{workspace_id}/legacy-memory")
def historical_notes(workspace_id: str,scope: Literal["workspace","agent_md"]="workspace",s: Session=DB):
    from ..knowledge.memory import path_for,read,workspace_root
    ws = workspace(s,workspace_id)
    root = workspace_root(s,ws.id)
    if not path_for(root,scope).is_file():
        return {"scope":scope,"content":"","version":0}
    row = read(root=root,scope=scope)
    return {key:value for key,value in row.items() if key!="path"}
