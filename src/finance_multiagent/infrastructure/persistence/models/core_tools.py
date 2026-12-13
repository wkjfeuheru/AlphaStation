"""Durable core-tool calls and provenance of mutable workspace files."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class WorkspaceToolCall(Base):
    __tablename__ = "workspace_tool_calls"
    __table_args__ = (UniqueConstraint("workspace_id", "scope", "call_key"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    scope: Mapped[str]
    call_key: Mapped[str]
    tool: Mapped[str]
    args_hash: Mapped[str]
    status: Mapped[str]
    execution_id: Mapped[UUID | None]
    state: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkspaceToolFile(Base):
    __tablename__ = "workspace_tool_files"
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(primary_key=True)
    sha256: Mapped[str]
    provenance_ids: Mapped[list] = mapped_column(JSONB)
    artifact_refs: Mapped[list] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
