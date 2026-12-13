"""Persistent identities for root execution, tool calls and research budgets."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Integer, Numeric, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from finance_multiagent.infrastructure.persistence.models.models import Base


class PlanRun(Base):
    __tablename__ = 'plan_runs'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    plan_id: Mapped[UUID] = mapped_column(Uuid)
    attempt: Mapped[int]
    expected_plan_version: Mapped[int]
    status: Mapped[str]
    lease_token: Mapped[UUID] = mapped_column(Uuid)
    lease_epoch: Mapped[int] = mapped_column(BigInteger)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supersedes_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    resolved_inputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    input_fingerprint: Mapped[str]
    effective_grant: Mapped[dict] = mapped_column(JSONB, default=dict)
    tool_surface_hash: Mapped[str | None]
    skill_binding: Mapped[dict | None] = mapped_column(JSONB)
    checkpoint_id: Mapped[str | None]
    output_ports: Mapped[dict | None] = mapped_column(JSONB)
    usage_json: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ToolInvocation(Base):
    __tablename__ = 'tool_invocations'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    plan_id: Mapped[UUID] = mapped_column(Uuid)
    plan_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    task_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    logical_call_id: Mapped[str]
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    tool: Mapped[str]
    params_hash: Mapped[str]
    status: Mapped[str]
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    provenance_ids: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecoveryContext(Base):
    __tablename__ = 'recovery_contexts'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(Uuid)
    plan_run_id: Mapped[UUID] = mapped_column(Uuid)
    plan_version: Mapped[int]
    checkpoint_ref: Mapped[dict] = mapped_column(JSONB)
    unresolved_call_ids: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EventReceipt(Base):
    __tablename__ = 'event_receipts'
    consumer_id: Mapped[str] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BudgetAccount(Base):
    __tablename__ = 'budget_accounts'
    plan_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    dimension: Mapped[str] = mapped_column(primary_key=True)
    limit_amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    closure_reserve: Mapped[Decimal] = mapped_column(Numeric(24, 6), default=0)
    held: Mapped[Decimal] = mapped_column(Numeric(24, 6), default=0)
    spent: Mapped[Decimal] = mapped_column(Numeric(24, 6), default=0)
    version: Mapped[int] = mapped_column(default=1)


class BudgetEntry(Base):
    __tablename__ = 'budget_entries'
    plan_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    dimension: Mapped[str] = mapped_column(primary_key=True)
    identity: Mapped[str] = mapped_column(primary_key=True)
    task_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    held: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    status: Mapped[str]
    closure: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
