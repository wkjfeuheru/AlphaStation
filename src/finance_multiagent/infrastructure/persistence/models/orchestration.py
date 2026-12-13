from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from finance_multiagent.infrastructure.persistence.models.models import Base


class Dependency(Base):
    active: Mapped[bool] = mapped_column(default=True)
    plan_version: Mapped[int] = mapped_column(primary_key=True, default=1)
    from_task_version: Mapped[int] = mapped_column(default=1)
    to_task_version: Mapped[int] = mapped_column(default=1)
    __tablename__ = "task_dependencies"
    plan_id: Mapped[UUID] = mapped_column(primary_key=True)
    from_task_id: Mapped[UUID] = mapped_column(primary_key=True)
    to_task_id: Mapped[UUID] = mapped_column(primary_key=True)


class PlanEvent(Base):
    __tablename__ = "plan_events"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    thread_id: Mapped[UUID | None]
    thread_seq: Mapped[int | None]
    seq: Mapped[int]
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Skill(Base):
    __tablename__ = "skill_registry"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    current_bundle_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(default="enabled")
    adapter: Mapped[str]
    user_selectable: Mapped[bool]
    allowed_profiles: Mapped[list] = mapped_column(JSONB)
    required_capabilities: Mapped[list] = mapped_column(JSONB)
    references: Mapped[list] = mapped_column(JSONB)
    description: Mapped[str]
    workflow_name: Mapped[str | None]


class Bundle(Base):
    __tablename__ = "skill_bundles"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    version: Mapped[str]
    fingerprint: Mapped[str]
    manifest_hash: Mapped[str]
    bundle_uri: Mapped[str]
    manifest: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Workflow(Base):
    __tablename__ = "workflow_templates"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    skill_name: Mapped[str]
    skill_fingerprint: Mapped[str]
    bundle_uri: Mapped[str]
    template_path: Mapped[str]
    template_hash: Mapped[str]
    parsed: Mapped[dict] = mapped_column(JSONB)
