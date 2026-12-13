"""A persisted sandbox execution owns bounded capacity and a staged result."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class SandboxExecution(Base):
    __tablename__ = "sandbox_executions"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_id: Mapped[UUID | None]
    task_version: Mapped[int]
    task_run_id: Mapped[UUID | None]
    plan_run_id: Mapped[UUID | None]
    parent_id: Mapped[UUID | None]
    logical_id: Mapped[str]
    language: Mapped[str]
    status: Mapped[str]
    slots: Mapped[int]
    code_hash: Mapped[str]
    stage_hash: Mapped[str]
    source_ref: Mapped[dict] = mapped_column(JSONB)
    configuration: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None]
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    queue_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
