"""Reuse the existing scoped, provenance-bound artifact publication path."""
import hashlib
import json

from sqlalchemy import select
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.provenance.evidence import run_content
from finance_multiagent.application.provenance.evidence import source_receipts
from finance_multiagent.application.provenance.evidence import require_receipts
from finance_multiagent.application.provenance.evidence import material_refs
from finance_multiagent.application.research.ownership import owned_scope


class ResearchArtifacts:
    def __init__(self, owner):
        self.owner = dict(owner)

    def offload(self, context, call, result):
        raw = json.dumps(result.content, ensure_ascii=False, allow_nan=False).encode()
        require(len(raw) <= 32 * 1024 * 1024, "payload_too_large", "工具结果超过产物限制")
        fingerprint = hashlib.sha256(raw).hexdigest()
        port = "tool-results/" + hashlib.sha256(call.logical_id.encode()).hexdigest()
        with session_factory()() as session:
            plan, task, run, _ = owned_scope(session, self.owner)
            require(str(plan.workspace_id) == context.run.workspace_id, "permission_denied", "产物工作区不匹配")
            require(run_content(session, run, result.content) == result.content,
                    "source_authorization_required", "工具结果来源已失效")
            refs = source_receipts(session, material_refs(result.content), plan.workspace_id)
            require_receipts(session, refs)
            prior = session.scalar(select(Artifact).where(Artifact.logical_id == f"{task.id.hex}/{port}",
                Artifact.workspace_id == plan.workspace_id, Artifact.is_current.is_(True)))
            if prior:
                require(prior.sha256 == fingerprint, "idempotency_conflict", "工具结果产物内容发生变化")
                return {"artifact_id": encode_id("art", prior.id), "version": prior.version,
                        "content_hash": "sha256:" + prior.sha256}
            reference = write_artifact(session, plan, task, run, port, raw, kind="file", mime="application/json")
            session.commit()
            return reference

from io import BytesIO
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.storage.objects import object_store, bucket_name

def write_artifact(session, plan, task, run, port, value, kind=None, mime="application/json"):
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    root_run = isinstance(run, PlanRun)
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    identity = new_uuid()
    key = f"artifacts/{plan.workspace_id.hex}/{identity.hex}.json"
    object_store().put_object(bucket_name(), key, BytesIO(raw), len(raw), content_type=mime)
    logical = f"{task.id.hex}/{port}"
    previous = session.scalar(
        select(Artifact).where(Artifact.logical_id == logical).order_by(Artifact.version.desc()).limit(1)
    )
    if previous and previous.is_current:
        previous.is_current = False
        session.flush()
    row = Artifact(
        id=identity,
        workspace_id=plan.workspace_id,
        plan_id=plan.id,
        thread_id=plan.origin_thread_id,
        task_id=None if root_run else task.id,
        task_run_id=None if root_run else run.id,
        plan_run_id=run.id if root_run else None,
        kind=kind or (port if port in {"facts", "evidence", "analysis"} else "file"),
        logical_id=logical,
        version=previous.version + 1 if previous else 1,
        is_current=True,
        storage_uri="s3://" + bucket_name() + "/" + key,
        mime=mime,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        created_by=task.profile or "system",
        created_at=now(),
    )
    session.add(row)
    return {
        "artifact_id": encode_id("art", row.id),
        "version": row.version,
        "content_hash": "sha256:" + row.sha256,
    }

