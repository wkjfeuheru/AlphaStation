"""S5 persistent research context, memory publication, evidence and assets."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finance_multiagent.infrastructure.persistence.models.models import Base


class ContextSnapshot(Base):
    __tablename__ = "research_context_snapshots"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    run_kind: Mapped[str]
    run_id: Mapped[UUID]
    state_hash: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StructuredMemory(Base):
    workspace_id: Mapped[UUID | None]
    key: Mapped[str | None]
    candidate_id: Mapped[UUID | None]
    __tablename__ = "structured_memories"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    logical_id: Mapped[UUID]
    revision: Mapped[int]
    content: Mapped[dict] = mapped_column(JSONB)
    source_event_id: Mapped[UUID]
    current: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MemoryJob(Base):
    __tablename__ = "memory_write_jobs"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    source_event_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    logical_id: Mapped[UUID]
    expected_revision: Mapped[int]
    payload: Mapped[dict] = mapped_column(JSONB)
    payload_hash: Mapped[str]
    status: Mapped[str]
    attempts: Mapped[int]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MemoryHead(Base):
    candidate_id: Mapped[UUID | None]
    schema_version: Mapped[int] = mapped_column(default=1)
    __tablename__ = "memory_publications"
    logical_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    revision: Mapped[int]
    point_id: Mapped[UUID]
    collection: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemoryTombstone(Base):
    __tablename__ = "memory_tombstones"
    logical_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    workspace_id: Mapped[UUID | None]
    revision: Mapped[int]
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SourcePolicy(Base):
    __tablename__ = "source_usage_policies"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    source: Mapped[str]
    tool: Mapped[str]
    version: Mapped[int]
    workspace_id: Mapped[UUID]
    basis: Mapped[str]
    use: Mapped[dict] = mapped_column("permissions", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProvenanceAccess(Base):
    __tablename__ = "provenance_access"
    provenance_id: Mapped[UUID] = mapped_column(primary_key=True)
    policy_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str]


class EvidenceItem(Base):
    __tablename__ = "evidence_items"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID | None]
    provenance_id: Mapped[UUID | None]
    file_id: Mapped[UUID | None]
    processing_id: Mapped[UUID | None]
    ordinal: Mapped[int]
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProcessingRecord(Base):
    __tablename__ = "processing_records"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    file_id: Mapped[UUID]
    input_hash: Mapped[str]
    parser_version: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CalculationRecord(Base):
    __tablename__ = "calculation_records"
    execution_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    task_run_id: Mapped[UUID | None]
    plan_run_id: Mapped[UUID | None]
    metadata_json: Mapped[dict] = mapped_column("metadata",JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FileBinding(Base):
    __tablename__ = "research_file_bindings"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    file_id: Mapped[UUID]
    file_hash: Mapped[str]
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeAsset(Base):
    __tablename__ = "knowledge_assets"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    file_id: Mapped[UUID]
    file_hash: Mapped[str]
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CleanupJob(Base):
    __tablename__ = "knowledge_cleanup_jobs"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    kind: Mapped[str]
    target_id: Mapped[UUID]
    state: Mapped[str]
    progress: Mapped[dict] = mapped_column(JSONB)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int]
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
