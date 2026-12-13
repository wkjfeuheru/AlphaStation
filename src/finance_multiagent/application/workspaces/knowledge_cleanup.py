"""Durable deletion with dependency protection and source-expiry reconciliation."""
from datetime import datetime, timedelta

from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.knowledge import FileBinding
from finance_multiagent.infrastructure.persistence.models.knowledge import KnowledgeAsset
from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
from finance_multiagent.infrastructure.persistence.models.knowledge import SourcePolicy
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.application.provenance.evidence import latest
from finance_multiagent.infrastructure.filesystem.uploads import checked_upload_path
from finance_multiagent.infrastructure.filesystem.uploads import verify_upload
from finance_multiagent.application.workspaces.service import policy_from_env
from finance_multiagent.application.operations.release import permit_work
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


def impact(session,file):
    ident = encode_id("file",file.id)
    bound = set(session.scalars(select(FileBinding.plan_id).where(FileBinding.file_id==file.id)))
    # Include scopes that predate persistent bindings and historical detached bindings.
    for row in session.scalars(select(Plan).where(Plan.workspace_id==file.workspace_id)):
        if any((item.get("file_id") if isinstance(item,dict) else item)==ident
               for item in (row.inputs or {}).get("attachments", [])):
            bound.add(row.id)
    turns = []
    for turn in session.scalars(select(Turn).where(Turn.workspace_id==file.workspace_id,
                          Turn.input_json["attachments"].contains([{"file_id":ident}]))):
        turns.append(encode_id("tu",turn.id))
    items = list(session.scalars(select(EvidenceItem.id).where(EvidenceItem.file_id==file.id)))
    detail = {"file_id":ident,"sha256":file.sha256,"plans":sorted(encode_id("pl",i) for i in bound),
              "turns":sorted(turns),"evidence":sorted(encode_id("ev",i) for i in items)}
    return {**detail,"blocked":bool(bound or items or turns),"snapshot":digest(detail)}


def _job(session, workspace, kind, target, progress):
    row = session.scalar(select(CleanupJob).where(CleanupJob.kind==kind,CleanupJob.target_id==target))
    if row:
        return row
    row = CleanupJob(id=new_uuid(),workspace_id=workspace,kind=kind,target_id=target,state="pending",
                     progress=progress,available_at=now(),attempts=0,created_at=now())
    session.add(row)
    session.flush()
    return row


def upload_directory(file):
    path = checked_upload_path(file.storage_uri, file.id, file.workspace_id, policy_from_env())
    try:
        parent = path.parent.stat()
    except OSError as exc:
        raise DomainError("cleanup_unavailable", "上传目录暂不可用") from exc
    return path, [parent.st_dev, parent.st_ino]


def request_deletion(session,asset,file,snapshot):
    require(asset.archived_at is not None,"state_conflict","请先归档知识资产")
    require(file.origin=="upload" and file.sha256 == asset.file_hash,"permission_denied","仅支持清理已核验的上传副本")
    check = impact(session,file)
    require(check["snapshot"]==snapshot,"stale_version","文件依赖已变化，请重新核对")
    require(not check["blocked"],"evidence_dependency","文件仍被保留的研究、证据或对话使用")
    _, identity = upload_directory(file)
    return _job(session,file.workspace_id,"asset",file.id,{"snapshot":snapshot,"sha256":file.sha256,
                "upload_dir":identity,
                "objects":{"upload":"pending"}})


def schedule_expired(session):
    if not permit_work(session):
        return
    rows = list(session.scalars(select(ProvenanceAccess).where(ProvenanceAccess.state=="available",
            ProvenanceAccess.expires_at<=now()).order_by(ProvenanceAccess.expires_at).limit(16).with_for_update(skip_locked=True)))
    for row in rows:
        policy = session.get(SourcePolicy,row.policy_id)
        row.state = "expired"
        _job(session,row.workspace_id,"expiry",row.provenance_id,{"policy_id":str(policy.id),
            "objects":{"result":"pending","metadata":"pending"}})
    session.commit()


def _remove_upload(session,job):
    row = session.get(File,job.target_id,with_for_update=True)
    require(row and row.workspace_id==job.workspace_id and row.sha256==job.progress["sha256"] and row.origin=="upload",
            "input_fingerprint_mismatch","待删除版本已变化")
    require(not impact(session,row)["blocked"],"evidence_dependency","发现仍依赖这份上传副本的资料")
    require(not session.scalar(select(KnowledgeAsset.id).where(KnowledgeAsset.file_id==row.id,
                                                                KnowledgeAsset.archived_at.is_(None)).limit(1)),
            "evidence_dependency","存在活动知识资产")
    path, identity = upload_directory(row)
    expected = job.progress.get("upload_dir")
    require(expected is not None, "input_fingerprint_mismatch", "历史清理任务须经 API 重新核验上传目录")
    require(expected == identity, "cleanup_unavailable", "上传目录与登记卷不一致")
    staged = path.with_name(f".cleanup-{job.id}-{row.id}")
    phase = job.progress["objects"]["upload"]
    if phase != "staged":
        if path.exists():
            require(not staged.exists() and not staged.is_symlink(), "input_fingerprint_mismatch", "清理暂存位置已占用")
            verify_upload(path, row.sha256)
            path.rename(staged)
        # Also resumes a rename that succeeded before the database commit.
        verify_upload(staged, row.sha256)
        row.removed_at = row.removed_at or now()
        job.progress = {**job.progress, "upload_dir":identity, "objects":{"upload":"staged"}}
        return
    require(not path.exists() and not staged.is_symlink(),
            "input_fingerprint_mismatch", "清理暂存状态不一致")
    if staged.exists():
        verify_upload(staged, row.sha256)
        staged.unlink()
    row.removed_at = row.removed_at or now()
    row.preview_text = None
    job.progress = {**job.progress,"objects":{"upload":"removed"}}


def _expire(session,job):
    access = session.get(ProvenanceAccess,job.target_id,with_for_update=True)
    parent = session.get(ProvenanceRecord,job.target_id,with_for_update=True)
    require(access and parent and access.workspace_id==job.workspace_id==parent.workspace_id
            and str(access.policy_id)==job.progress["policy_id"],
            "source_authorization_required","来源到期范围未通过核验")
    if access.state=="purged":
        return
    policy = session.get(SourcePolicy, access.policy_id)
    current = latest(session, access.workspace_id, policy.source, policy.tool)
    require(current, "source_authorization_required", "无法核验当前来源保留政策")
    deadline = min(access.expires_at, current.valid_until,
                   parent.created_at + timedelta(days=current.use["retention_days"]))
    require(deadline <= now(), "source_authorization_required", "来源仍在获准保留期限内")
    access.expires_at = deadline
    ref = parent.result_artifact_ref or {}
    if ref.get("artifact_id"):
        from finance_multiagent.infrastructure.storage.objects import bucket_name
        from finance_multiagent.infrastructure.storage.objects import object_store
        art = session.get(Artifact,decode_id("art",ref["artifact_id"]))
        prefix = f"s3://{bucket_name()}/provenance/{job.workspace_id.hex}/"
        require(art and art.workspace_id==job.workspace_id and art.storage_uri.startswith(prefix)
                and art.logical_id=="provenance/"+parent.id.hex,"input_fingerprint_mismatch","来源对象归属校验失败")
        key = art.storage_uri.split("/",3)[3]
        require(key == f"provenance/{job.workspace_id.hex}/{art.id.hex}.json",
                "input_fingerprint_mismatch","来源对象键与登记标识不一致")
        store, bucket = object_store(), bucket_name()
        def versions():
            return [obj for obj in store.list_objects(bucket, prefix=key, recursive=True, include_version=True)
                    if obj.object_name == key]
        for obj in versions():
            store.remove_object(bucket, key, version_id=obj.version_id)
        require(not versions(), "cleanup_unavailable", "来源对象仍有未清除的版本")
    else:
        require(not ref,"source_authorization_required","来源仍有未核验的外部副本")
    parent.raw_result,parent.result_artifact_ref,parent.snippet,parent.locator,parent.uri = None,None,None,None,None
    parent.params_redacted,parent.warnings = None,[]
    for item in session.scalars(select(EvidenceItem).where(EvidenceItem.provenance_id==parent.id)):
        item.metadata_json = {"availability":"expired","policy_id":str(access.policy_id)}
    access.state = "purged"
    policies = session.scalars(select(SourcePolicy).where(
        SourcePolicy.workspace_id == access.workspace_id, SourcePolicy.source == policy.source,
        SourcePolicy.tool == policy.tool, SourcePolicy.version >= policy.version))
    backup_limits = [datetime.fromisoformat(p.use["backup_retention_until"]) for p in policies
                     if p.use.get("backup_retention_until")]
    job.progress = {**job.progress, "objects":{"result":"removed","metadata":"minimized"},
                    "scope":"primary_provenance", "backup":{"status":"unverified",
                    "retention_until":min(backup_limits).isoformat() if backup_limits else None}}


def process_one():
    with session_factory()() as session:
        if not permit_work(session):
            return False
        job = session.scalar(select(CleanupJob).where(CleanupJob.state=="pending",CleanupJob.available_at<=now())
            .order_by(CleanupJob.created_at).limit(1).with_for_update(skip_locked=True))
        if not job:
            return False
        job.attempts += 1
        try:
            with session.begin_nested():
                (_expire if job.kind=="expiry" else _remove_upload)(session,job)
            if job.kind != "asset" or job.progress["objects"]["upload"] == "removed":
                job.state = "succeeded"
            job.error = None
        except Exception as exc:
            job.error = getattr(exc,"code","cleanup_unavailable")
            job.state = "blocked" if job.error in {"evidence_dependency","input_fingerprint_mismatch",
                      "source_authorization_required"} else ("failed" if job.attempts>=6 else "pending")
            job.available_at = now()+timedelta(seconds=2**job.attempts)
        session.commit()
        return True
