"""Lease-based format jobs. Explicit failures stay failed until the user retries."""
import hashlib
import logging
from datetime import timedelta
from io import BytesIO

from sqlalchemy import and_, or_, select

from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.application.delivery.results import service as delivery
from finance_multiagent.application.delivery.results import render as result_render
from finance_multiagent.application.research import root_state as root
from finance_multiagent.shared.clock import now
from finance_multiagent.application.delivery.results.quality import ResultBody
from finance_multiagent.shared.errors import require

LOG = logging.getLogger(__name__)
LEASE = timedelta(seconds=180)


def enqueue(session, record, format, *, requested=False):
    row = session.scalar(select(db.Export).where(db.Export.delivery_id == record.id, db.Export.format == format))
    if not row:
        row = db.Export(id=new_uuid(), delivery_id=record.id, format=format, render_version=result_render.TEMPLATE_VERSION,
                        status="pending", attempt=1, metadata_json={"requested":requested}, created_at=now())
        session.add(row)
        session.flush()
    elif requested and row.status in {"pending","running","failed"}:
        row.metadata_json={**row.metadata_json,"requested":True}
    return row


def retry(session, row):
    require(row.status == "failed", "state_conflict", "只能重试已明确失败的导出")
    _, _, plan = scope(session, row)
    from finance_multiagent.application.research import budget as execution_budget
    key = f"export:{row.id}:retry:{row.attempt + 1}"
    execution_budget.hold(session, plan.id, "recoveries", key, 1, closure=True)
    execution_budget.settle(session, plan.id, "recoveries", key, 1)
    row.status, row.lease_token, row.lease_until, row.error, row.ended_at = "pending", None, None, None, None
    row.attempt += 1
    return row


def scope(session, row):
    record = session.get(db.DeliveryRecord, row.delivery_id)
    result = session.get(db.ResultVersion, record.result_version_id)
    plan = session.get(Plan, result.plan_id, populate_existing=True)
    return record, result, plan


def check_access(session, row, *, release):
    record, result, plan = scope(session, row)
    require(plan.execution_status == "SUCCEEDED" and delivery.review_state(session, result.id) == "passed",
            "artifact_not_exportable", "结果尚未通过适用审核")
    if release:
        require(row.status == "succeeded" and delivery.confirmation_valid(session, record, result, plan),
                "artifact_not_exportable", "文件尚未完成或未获得此用途的本人确认")
    body = ResultBody.model_validate(result.body)
    return record, result, plan, body, delivery.source_manifest(session, plan, body, purpose=record.purpose)


def artifact_access(session, artifact):
    if artifact.logical_id.startswith("delivery-export/"):
        row = session.scalar(select(db.Export).where(db.Export.artifact_id == artifact.id))
        require(row, "artifact_not_exportable", "找不到文件的交付记录")
        check_access(session, row, release=True)
        return row
    parts = artifact.logical_id.split("/")
    if len(parts) == 3 and parts[1] == "review":
        from uuid import UUID
        result = session.get(db.ResultVersion, UUID(parts[2]))
        require(result and result.plan_id == artifact.plan_id, "not_found", "审核材料不存在")
        plan = session.get(Plan, result.plan_id)
        delivery.source_manifest(session, plan, ResultBody.model_validate(result.body))
    return None


def claim(session, job_id=None):
    from finance_multiagent.application.operations.release import permit_work

    if not permit_work(session):
        return None
    query = select(db.Export).where(or_(db.Export.status == "pending",
        and_(db.Export.status == "running", db.Export.lease_until <= now())))
    if job_id:
        query = query.where(db.Export.id == job_id)
    row = session.scalar(query.order_by(db.Export.created_at, db.Export.id).limit(1).with_for_update(skip_locked=True))
    if row is None:
        return None
    row.status, row.lease_token, row.lease_until = "running", new_uuid(), now() + LEASE
    return row.id, row.lease_token


def _failure(session, job_id, token, error):
    original = session.get(db.Export, job_id)
    if original is None:
        return
    record, result, plan = scope(session, original)
    root.locked(session, plan.id)
    delivery.lock_delivery(session, record.id)
    row = session.get(db.Export, job_id, with_for_update=True, populate_existing=True)
    if row.status != "running" or row.lease_token != token or row.lease_until <= now():
        return
    row.status, row.error, row.ended_at = "failed", error, now()
    row.lease_token, row.lease_until = None, None
    root.emit(session, plan.id, "export.failed", {"export_id":encode_id("ex",row.id), "format":row.format, "error":error,
        "result_version_id":encode_id("rv",result.id), "attempt":row.attempt, "required":row.format in record.required,
        "requested":bool(row.metadata_json.get("requested"))})


def process_one(job_id=None):
    with session_factory()() as session:
        selected = claim(session, job_id)
        session.commit()
    if not selected:
        return False
    job_id, token = selected
    try:
        with session_factory()() as session:
            row = session.get(db.Export, job_id)
            record, result, plan, body, sources = check_access(session, row, release=False)
            format, purpose, content_hash = row.format, record.purpose, result.content_hash
            version, workspace_id = encode_id("rv", result.id), plan.workspace_id
            require(row.render_version == result_render.TEMPLATE_VERSION, "render_failed", "当前部署不支持冻结的渲染版本")
        require(format not in {"csv", "xlsx"} or bool(body.tables), "render_failed", "当前版本没有可导出的数据表")
        mime, filename, data = result_render.render(format, body, sources,
            version=version, content_hash=content_hash, purpose=purpose)
        sha = hashlib.sha256(data).hexdigest()
        key = f"artifacts/{workspace_id.hex}/delivery/{job_id.hex}/{sha}"
        bucket = bucket_name()
        object_store().put_object(bucket, key, BytesIO(data), len(data), content_type=mime)
        with session_factory()() as session:
            existing = session.get(db.Export, job_id)
            record, result, unlocked = scope(session, existing)
            plan = root.locked(session, unlocked.id)
            record = delivery.lock_delivery(session, record.id)
            row = session.get(db.Export, job_id, with_for_update=True, populate_existing=True)
            if row.lease_token != token or row.status != "running" or row.lease_until <= now():
                return True
            check_access(session, row, release=False)
            artifact = Artifact(id=new_uuid(), workspace_id=plan.workspace_id, plan_id=plan.id,
                thread_id=plan.origin_thread_id, plan_run_id=result.plan_run_id, kind="file",
                logical_id=f"delivery-export/{row.id.hex}", version=1, is_current=True,
                storage_uri=f"s3://{bucket}/{key}", mime=mime, size_bytes=len(data), sha256=sha,
                created_by="system", created_at=now())
            session.add(artifact)
            session.flush()
            row.artifact_id, row.filename, row.status, row.ended_at = artifact.id, filename, "succeeded", now()
            row.lease_token, row.lease_until = None, None
            requested=bool(row.metadata_json.get("requested"))
            row.metadata_json = {"sha256": sha, "size_bytes": len(data), "content_hash": content_hash,
                                 "container_format": "zip" if format == "csv" else format}
            if format == "csv":
                from zipfile import ZipFile
                with ZipFile(BytesIO(data)) as bundle:
                    row.metadata_json = {**row.metadata_json, "integrity": "verified",
                        "members": [{"name": name, "sha256": hashlib.sha256(bundle.read(name)).hexdigest(),
                            "role": {"sources.json":"sources", "README.md":"readme"}.get(name,"data"),
                            "result_version_id": version} for name in sorted(bundle.namelist())]}
            session.flush()
            root.emit(session, plan.id, "export.completed", {"export_id":encode_id("ex",row.id), "format":format,
                "result_version_id":version, "attempt":row.attempt, "required":format in record.required,"requested":requested})
            delivery.refresh(session, record, result, plan)
            session.commit()
    except Exception as exc:
        LOG.warning("Export %s failed (%s)", job_id, type(exc).__name__)
        with session_factory()() as session:
            _failure(session, job_id, token, exc.code if isinstance(exc, DomainError) else "render_failed")
            session.commit()
    return True


def serve(stopping):
    while not stopping.wait(0.5):
        try:
            process_one()
        except Exception as exc:
            LOG.warning("Export worker could not reconcile a job (%s)", type(exc).__name__)
