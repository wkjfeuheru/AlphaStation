from datetime import datetime
from uuid import UUID
from sqlalchemy import BigInteger, DateTime, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from .models import Base


class SessionLogStream(Base):
    __tablename__ = "session_log_streams"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    seq: Mapped[int] = mapped_column(BigInteger, default=0)
    archived_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    parts: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None]
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SessionLogEntry(Base):
    __tablename__ = "session_log_entries"
    __table_args__ = (UniqueConstraint("stream_id", "seq"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    stream_id: Mapped[UUID]
    seq: Mapped[int] = mapped_column(BigInteger)
    body: Mapped[dict] = mapped_column(JSONB)


class MemoryGenerationJob(Base):
    __tablename__ = "memory_generation_jobs"
    __table_args__ = (UniqueConstraint("kind", "source_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    stream_id: Mapped[UUID]
    source_id: Mapped[UUID]
    kind: Mapped[str]
    status: Mapped[str]
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    attempts: Mapped[int] = mapped_column(default=0)
    calls: Mapped[int] = mapped_column(default=0)
    input_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MemoryCandidate(Base):
    __tablename__ = "memory_candidates"
    __table_args__ = (UniqueConstraint("workspace_id", "source_id", "fingerprint"),)
    kind: Mapped[str] = mapped_column(default="experience")
    target_id: Mapped[UUID | None]
    expected_revision: Mapped[int] = mapped_column(default=0)
    reason: Mapped[str | None]
    operation: Mapped[str] = mapped_column(default="create")
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    stream_id: Mapped[UUID]
    source_id: Mapped[UUID]
    fingerprint: Mapped[str]
    origin: Mapped[str]
    content: Mapped[dict] = mapped_column(JSONB)
    confidence: Mapped[float]
    status: Mapped[str]
    version: Mapped[int] = mapped_column(default=1)
    decision: Mapped[dict | None] = mapped_column(JSONB)
    publication_id: Mapped[UUID | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
