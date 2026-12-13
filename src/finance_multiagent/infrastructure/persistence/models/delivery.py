"""Immutable results and their separate review, confirmation and export records."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class ReviewProcess(Base):
    __tablename__ = "review_processes"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID]
    logical_id: Mapped[UUID]
    parent_version_id: Mapped[UUID | None]
    requested_by: Mapped[UUID]
    request_key: Mapped[str | None]
    request_hash: Mapped[str | None]
    max_cycles: Mapped[int]
    cycles: Mapped[int]
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResultVersion(Base):
    __tablename__ = "result_versions"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    plan_run_id: Mapped[UUID]
    process_id: Mapped[UUID]
    logical_id: Mapped[UUID]
    parent_id: Mapped[UUID | None]
    version: Mapped[int]
    content_hash: Mapped[str]
    body: Mapped[dict] = mapped_column(JSONB)
    change_summary: Mapped[str | None]
    affected_sections: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReviewRun(Base):
    __tablename__ = "review_runs"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    result_version_id: Mapped[UUID]
    cycle: Mapped[int]
    role: Mapped[str]
    rule_version: Mapped[str]
    status: Mapped[str]
    task_id: Mapped[UUID | None]
    task_run_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReviewCheck(Base):
    __tablename__ = "review_checks"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    review_run_id: Mapped[UUID]
    check_key: Mapped[str]
    outcome: Mapped[str]
    detail: Mapped[dict] = mapped_column(JSONB)


class ReviewFinding(Base):
    __tablename__ = "review_findings"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    review_run_id: Mapped[UUID]
    severity: Mapped[str]
    location: Mapped[str]
    detail: Mapped[dict] = mapped_column(JSONB)


class DeliveryRecord(Base):
    __tablename__ = "delivery_records"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    result_version_id: Mapped[UUID]
    purpose: Mapped[str]
    required: Mapped[list] = mapped_column(JSONB)
    status: Mapped[str]
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PendingAction(Base):
    __tablename__ = "pending_actions"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID | None]
    delivery_id: Mapped[UUID | None]
    user_id: Mapped[UUID]
    kind: Mapped[str]
    status: Mapped[str]
    version: Mapped[int]
    detail: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ActionResponse(Base):
    __tablename__ = "pending_action_responses"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    action_id: Mapped[UUID]
    action_version: Mapped[int]
    actor_id: Mapped[UUID]
    action: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Confirmation(Base):
    __tablename__ = "confirmations"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    delivery_id: Mapped[UUID]
    action_id: Mapped[UUID]
    result_version_id: Mapped[UUID]
    content_hash: Mapped[str]
    purpose: Mapped[str]
    user_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Export(Base):
    __tablename__ = "result_exports"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    delivery_id: Mapped[UUID]
    format: Mapped[str]
    render_version: Mapped[str]
    status: Mapped[str]
    attempt: Mapped[int]
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    artifact_id: Mapped[UUID | None]
    filename: Mapped[str | None]
    metadata_json: Mapped[dict] = mapped_column(JSONB)
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
