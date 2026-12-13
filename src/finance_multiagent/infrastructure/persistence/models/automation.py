from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"
    __table_args__ = {"schema": "scheduling"}
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    name: Mapped[str]
    status: Mapped[str]
    schedule_type: Mapped[str]
    timezone: Mapped[str]
    instructions: Mapped[str]
    schedule_config: Mapped[dict] = mapped_column(JSONB)
    end_type: Mapped[str]
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_runs: Mapped[int | None]
    run_count: Mapped[int]
    version: Mapped[int]
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_id: Mapped[UUID | None]
    last_run_status: Mapped[str | None]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ScheduledRun(Base):
    __tablename__ = "task_runs"
    __table_args__ = {"schema": "scheduling"}
    id: Mapped[UUID] = mapped_column(primary_key=True)
    scheduled_task_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    trigger_type: Mapped[str]
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    outcome_json: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    task_snapshot: Mapped[dict] = mapped_column(JSONB)
    thread_id: Mapped[UUID | None]
    turn_id: Mapped[UUID | None]
    idempotency_key: Mapped[str]
    error_code: Mapped[str | None]
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
