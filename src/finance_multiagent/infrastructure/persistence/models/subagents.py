"""Delegation commands and their actual execution attempts."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class SubagentDispatch(Base):
    __tablename__ = "subagent_dispatches"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_id: Mapped[UUID]
    task_version: Mapped[int]
    requested_by_run_id: Mapped[UUID]
    request_id: Mapped[str]
    request_hash: Mapped[str]
    role_id: Mapped[str]
    role_version: Mapped[str]
    role_fingerprint: Mapped[str]
    grant: Mapped[dict] = mapped_column("capability_grant", JSONB)
    input_refs: Mapped[list] = mapped_column(JSONB)
    goal: Mapped[str]
    expected_outputs: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SubagentInstance(Base):
    __tablename__ = "subagent_instances"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    dispatch_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_id: Mapped[UUID]
    task_run_id: Mapped[UUID]
    parent_plan_run_id: Mapped[UUID]
    depth: Mapped[int]
    effective_grant: Mapped[dict] = mapped_column(JSONB)
    loaded: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

