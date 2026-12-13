"""Durable research routing and versioned control commands."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class RouteDecision(Base):
    __tablename__ = "route_decisions"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID]
    plan_run_id: Mapped[UUID | None]
    previous_id: Mapped[UUID | None]
    decision: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PlanChange(Base):
    __tablename__ = "plan_changes"

    plan_id: Mapped[UUID] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(primary_key=True)
    base_version: Mapped[int]
    new_version: Mapped[int]
    command_hash: Mapped[str]
    command: Mapped[dict] = mapped_column(JSONB)
    outcome: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Supplement(Base):
    __tablename__ = "supplements"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID]
    user_id: Mapped[UUID]
    source_turn_id: Mapped[UUID | None]
    content: Mapped[str]
    file_refs: Mapped[list] = mapped_column(JSONB)
    status: Mapped[str]
    applied_plan_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

