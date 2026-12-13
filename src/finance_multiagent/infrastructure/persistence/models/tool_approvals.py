from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from finance_multiagent.infrastructure.persistence.models.models import Base


class ToolApproval(Base):
    __tablename__ = "tool_approvals"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    user_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_id: Mapped[UUID | None]
    plan_version: Mapped[int]
    task_version: Mapped[int | None]
    namespace: Mapped[str]
    logical_id: Mapped[str]
    identity_key: Mapped[str] = mapped_column(unique=True)
    signature: Mapped[str]
    tool: Mapped[str]
    arguments: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str]
    version: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[UUID | None]
