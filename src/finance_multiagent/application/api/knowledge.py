from finance_multiagent.application.workspaces import knowledge_requests as use_cases
"""Authenticated S5 evidence, files, source policy and memory resources."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import db_session

router = APIRouter(prefix="/api/v1")
DB = Depends(db_session)


from finance_multiagent.application.workspaces.knowledge_requests import Attachment


from finance_multiagent.application.workspaces.knowledge_requests import Confirmation


from finance_multiagent.application.workspaces.knowledge_requests import Policy


@router.get("/evidence/{evidence_id}")
def evidence_detail(evidence_id: str,s: Session=DB):
    return use_cases.evidence_detail(evidence_id=evidence_id, s=s)


@router.get("/plans/{plan_id}/files")
def list_bindings(plan_id: str,s: Session=DB):
    return use_cases.list_bindings(plan_id=plan_id, s=s)


@router.get("/calculations/{calculation_id}")
def calculation(calculation_id: str, result_version_id: str | None=None,s: Session=DB):
    return use_cases.calculation(calculation_id=calculation_id, result_version_id=result_version_id, s=s)


@router.post("/plans/{plan_id}/file-bindings",status_code=201)
def bind(plan_id: str,body: Attachment,s: Session=DB):
    return use_cases.bind(plan_id=plan_id, body=body, s=s)


@router.delete("/plans/{plan_id}/file-bindings/{binding_id}",status_code=204)
def unbind(plan_id: str,binding_id: str,s: Session=DB):
    return use_cases.unbind(plan_id=plan_id, binding_id=binding_id, s=s)


@router.post("/plans/{plan_id}/files/{file_id}/parse")
def parse_file(plan_id: str,file_id: str,s: Session=DB):
    return use_cases.parse_file(plan_id=plan_id, file_id=file_id, s=s)


@router.get("/workspaces/{workspace_id}/knowledge-assets")
def assets(workspace_id: str,q: str="",include_archived: bool=False,s: Session=DB):
    return use_cases.assets(workspace_id=workspace_id, q=q, include_archived=include_archived, s=s)


@router.post("/workspaces/{workspace_id}/knowledge-assets",status_code=201)
def promote(workspace_id: str,body: Attachment,s: Session=DB):
    return use_cases.promote(workspace_id=workspace_id, body=body, s=s)


@router.post("/knowledge-assets/{asset_id}/archive")
def archive(asset_id: str,s: Session=DB):
    return use_cases.archive(asset_id=asset_id, s=s)


@router.get("/knowledge-assets/{asset_id}/deletion-impact")
def deletion_impact(asset_id: str,s: Session=DB):
    return use_cases.deletion_impact(asset_id=asset_id, s=s)


@router.post("/knowledge-assets/{asset_id}/deletion-jobs",status_code=202)
def deletion(asset_id: str,body: Confirmation,s: Session=DB):
    return use_cases.deletion(asset_id=asset_id, body=body, s=s)


@router.get("/deletion-jobs/{job_id}")
def cleanup_detail(job_id: str,s: Session=DB):
    return use_cases.cleanup_detail(job_id=job_id, s=s)


@router.post("/deletion-jobs/{job_id}/retry",status_code=202)
def retry_cleanup(job_id: str,s: Session=DB):
    return use_cases.retry_cleanup(job_id=job_id, s=s)


@router.post("/workspaces/{workspace_id}/source-usage-policies",status_code=201)
def source_policy(workspace_id: str,body: Policy,s: Session=DB):
    return use_cases.source_policy(workspace_id=workspace_id, body=body, s=s)


@router.get("/settings/archived-preferences")
def archived_preferences(s: Session=DB):
    return use_cases.archived_preferences(s)


@router.get("/workspaces/{workspace_id}/preferences")
def get_preferences(workspace_id: str,s: Session=DB):
    return use_cases.get_preferences(workspace_id,s)


@router.put("/workspaces/{workspace_id}/preferences/{key}")
def save_preference(workspace_id: str,key: str,body: use_cases.PreferenceWrite,s: Session=DB):
    return use_cases.save_preference(workspace_id,key,body,s)


@router.delete("/workspaces/{workspace_id}/preferences/{key}",status_code=204)
def delete_preference(workspace_id: str,key: str,if_match: int=Header(...,gt=0),s: Session=DB):
    use_cases.delete_preference(workspace_id,key,if_match,s)


@router.get("/workspaces/{workspace_id}/experiences")
def list_experiences(workspace_id: str,s: Session=DB):
    return use_cases.list_experiences(workspace_id,s)


@router.post("/workspaces/{workspace_id}/experiences/search")
def search_experiences(workspace_id: str,body: use_cases.ExperienceSearch,s: Session=DB):
    return use_cases.search_experiences(workspace_id,body,s)


@router.put("/workspaces/{workspace_id}/experiences/{memory_id}",status_code=202)
def edit_experience(workspace_id: str,memory_id: str,body: use_cases.ExperienceEdit,s: Session=DB):
    return use_cases.edit_experience(workspace_id,memory_id,body,s)


@router.get("/memories/{memory_id}")
def memory_detail(memory_id: str,s: Session=DB):
    return use_cases.memory_detail(memory_id=memory_id, s=s)


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: str, if_match: int = Header(..., gt=0), s: Session=DB):
    return use_cases.delete_memory(memory_id=memory_id, if_match=if_match, s=s)


@router.get("/memory-jobs/{job_id}")
def memory_status(job_id: UUID,s: Session=DB):
    return use_cases.memory_status(job_id=job_id, s=s)


@router.get("/workspaces/{workspace_id}/legacy-memory")
def historical_notes(workspace_id: str,scope: Literal["workspace","agent_md"]="workspace",s: Session=DB):
    return use_cases.historical_notes(workspace_id=workspace_id, scope=scope, s=s)


from pydantic import BaseModel, ConfigDict, Field


class MemoryDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(gt=0)
    decision: Literal['accept','reject']
    content: str | None = Field(default=None,min_length=1,max_length=1000)
    fields: dict[str,str] | None = None


@router.get('/workspaces/{workspace_id}/memory-candidates')
def memory_candidates(workspace_id: str, s: Session=DB):
    from sqlalchemy import select
    from finance_multiagent.application.accounts.access import current_user, owned_workspace
    from finance_multiagent.application.workspaces import memory_generation
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate
    from finance_multiagent.shared.errors import DomainError
    actor=current_user(s)
    ws=owned_workspace(s,actor,workspace_id)
    rows=s.scalars(select(MemoryCandidate).where(MemoryCandidate.workspace_id==ws.id,
        MemoryCandidate.actor_id==actor.id).order_by(MemoryCandidate.created_at.desc()).limit(50))
    items=[]
    for row in rows:
        try:
            items.append(memory_generation.visible(s,row,actor.id))
        except DomainError:
            items.append({'id':str(row.id),'status':'restricted','version':row.version})
    return {'items':items}


@router.post('/memory-candidates/{candidate_id}/decision')
def decide_memory(candidate_id: UUID, body: MemoryDecision, s: Session=DB):
    from finance_multiagent.application.accounts.access import current_user
    from finance_multiagent.application.workspaces import memory_generation
    row=memory_generation.decide(s,candidate_id,current_user(s).id,version=body.version,
                                decision=body.decision,content=body.content,fields=body.fields)
    result={'id':str(row.id),'status':row.status,'version':row.version}
    s.commit()
    return result


class MemoryGenerationRetry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    attempts: int = Field(ge=0)
    additional_calls: int = Field(default=0, ge=0, strict=True)
    additional_input_bytes: int = Field(default=0, ge=0, strict=True)


@router.get('/workspaces/{workspace_id}/memory-generation')
def generation_status(workspace_id: str, s: Session=DB):
    from finance_multiagent.application.accounts.access import current_user, owned_workspace
    from finance_multiagent.application.workspaces import memory_generation
    actor=current_user(s)
    workspace=owned_workspace(s,actor,workspace_id)
    return memory_generation.generation_status(s,workspace.id,actor.id)


@router.post('/memory-generation-jobs/{job_id}/retry',status_code=202)
def retry_generation(job_id: UUID, body: MemoryGenerationRetry, s: Session=DB):
    from finance_multiagent.application.accounts.access import current_user
    from finance_multiagent.application.workspaces import memory_generation
    row=memory_generation.retry(s,job_id,current_user(s).id,**body.model_dump())
    result={'id':str(row.id),'status':row.status}
    s.commit()
    return result


@router.get("/workspaces/{workspace_id}/source-usage-policies/cache")
def cache_settings(workspace_id: str, s: Session = DB):
    return use_cases.cache_settings(workspace_id, s)


@router.patch("/workspaces/{workspace_id}/source-usage-policies/cache")
def update_cache(workspace_id: str, body: use_cases.CacheUpdate, s: Session = DB):
    return use_cases.update_cache(workspace_id, body, s)
