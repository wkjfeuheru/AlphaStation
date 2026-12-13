from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB
from finance_multiagent.infrastructure.persistence.models.models import Base


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_id: Mapped[UUID]
    task_run_id: Mapped[UUID]
    artifact_id: Mapped[UUID]
    artifact_version: Mapped[int]
    superseded_by: Mapped[UUID | None]
    status: Mapped[str]
    question: Mapped[str | None]
    summary: Mapped[str | None]
    risk: Mapped[str | None]
    gate_summary: Mapped[list] = mapped_column(JSONB)
    assignee_id: Mapped[UUID | None]
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[UUID | None]
    decision: Mapped[str | None]
    comment: Mapped[str | None]
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
