import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    email: Mapped[str]
    display_name: Mapped[str]
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(default="member")
    status: Mapped[str] = mapped_column(default="active")
    last_login_at: Mapped[datetime | None]


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("name", name="uq_workspaces_name"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str]
    goal: Mapped[str | None]
    tickers: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    budget_caps: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    turn_warn_cny: Mapped[object] = mapped_column(Numeric(18, 6), default=5)
    turn_limit_cny: Mapped[object] = mapped_column(Numeric(18, 6), default=20)
    root_path: Mapped[str | None]
    bound_memory_private: Mapped[bool] = mapped_column(Boolean, server_default="false")
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(default="active")
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None]
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Thread(Base):
    __tablename__ = "threads"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    title: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="active")
    created_by: Mapped[str]
    last_turn_at: Mapped[datetime | None]
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class File(Base):
    __tablename__ = "files"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    path: Mapped[str]
    name: Mapped[str]
    mime: Mapped[str | None]
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None]
    origin: Mapped[str] = mapped_column(default="upload")
    readonly: Mapped[bool] = mapped_column(Boolean, default=False)
    preview_text: Mapped[str | None]
    storage_uri: Mapped[str]
    uploaded_by: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None]


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID | None]
    actor_id: Mapped[str]
    actor_role: Mapped[str | None]
    action: Mapped[str]
    target_type: Mapped[str | None]
    target_id: Mapped[uuid.UUID | None]
    detail: Mapped[dict | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)
    request_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Turn(Base):
    __tablename__ = "turns"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    seq: Mapped[int] = mapped_column(Integer)
    status: Mapped[str]
    input_json: Mapped[dict] = mapped_column(JSONB)
    requested_skill_refs: Mapped[list | None] = mapped_column(JSONB)
    skill_binding: Mapped[dict | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None]
    answer_json: Mapped[dict | None] = mapped_column(JSONB)
    checkpoint_id: Mapped[str | None]
    usage_json: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None]
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    steers: Mapped[list] = mapped_column(JSONB, default=list)
    heartbeat_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TurnEvent(Base):
    __tablename__ = "turn_events"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    turn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    thread_seq: Mapped[int] = mapped_column(BigInteger)
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Plan(Base):
    execution_mode: Mapped[str | None]
    route_decision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    orchestration: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    runtime_version: Mapped[int] = mapped_column(Integer, default=1)
    execution_status: Mapped[str | None]
    current_plan_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_epoch: Mapped[int] = mapped_column(BigInteger, default=0)
    event_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    active_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    root_spec: Mapped[dict | None] = mapped_column(JSONB)
    pause_requested: Mapped[bool] = mapped_column(default=False)
    activated_optional_task_keys: Mapped[list] = mapped_column(JSONB, default=list)
    posture: Mapped[str] = mapped_column(default="unknown")
    posture_reason: Mapped[str | None]
    template_name: Mapped[str | None]
    template_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    template_snapshot_hash: Mapped[str | None]
    template_bundle_ref: Mapped[dict | None] = mapped_column(JSONB)
    requested_skill_refs: Mapped[list | None] = mapped_column(JSONB)
    completion_verdict: Mapped[dict | None] = mapped_column(JSONB)
    evaluator_task_id: Mapped[uuid.UUID | None]
    __tablename__ = "plans"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    origin_thread_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    source: Mapped[str]
    mode_rationale: Mapped[str]
    status: Mapped[str] = mapped_column(default="draft")
    waiting_reason: Mapped[str | None]
    title: Mapped[str | None]
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    completion_policy: Mapped[dict] = mapped_column(JSONB)
    plan_version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Task(Base):
    task_version: Mapped[int] = mapped_column(Integer, default=1)
    logical_step_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    replaces_task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    correction_reason: Mapped[str | None]
    waiting_reason: Mapped[str | None]
    revision_count: Mapped[int] = mapped_column(default=0)
    workflow_tool_versions: Mapped[dict | None] = mapped_column(JSONB)
    __tablename__ = "tasks"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task_key: Mapped[str]
    kind: Mapped[str]
    profile: Mapped[str | None]
    brief: Mapped[dict] = mapped_column(JSONB, default=dict)
    tool_grant: Mapped[dict | None] = mapped_column(JSONB)
    skill_binding: Mapped[dict | None] = mapped_column(JSONB)
    input_bindings: Mapped[dict] = mapped_column(JSONB, default=dict)
    outputs_spec: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(default="PENDING")
    current_task_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    last_error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class TaskRun(Base):
    late_output_ports: Mapped[dict | None] = mapped_column(JSONB)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    task_version: Mapped[int] = mapped_column(Integer, default=1)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_epoch: Mapped[int] = mapped_column(BigInteger, default=0)
    supersedes_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by: Mapped[uuid.UUID | None]
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __tablename__ = "task_runs"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(default="running")
    resolved_inputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    input_fingerprint: Mapped[str]
    skill_binding: Mapped[dict | None] = mapped_column(JSONB)
    tool_surface_hash: Mapped[str | None]
    output_ports: Mapped[dict | None] = mapped_column(JSONB)
    checkpoint_id: Mapped[str | None]
    usage_json: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProvenanceRecord(Base):
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    invocation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    __tablename__ = "provenance_records"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    turn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    task_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    agent: Mapped[str]
    source: Mapped[str]
    tool: Mapped[str | None]
    endpoint: Mapped[str | None]
    params_hash: Mapped[str | None]
    params_redacted: Mapped[dict | None] = mapped_column(JSONB)
    as_of: Mapped[datetime | None]
    fetched_at: Mapped[datetime | None]
    result_hash: Mapped[str | None]
    raw_result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    result_artifact_ref: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    snippet: Mapped[str | None]
    uri: Mapped[str | None]
    locator: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="ok")
    freshness: Mapped[str | None]
    pit_quality: Mapped[str | None]
    request_id: Mapped[str | None]
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    warnings: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Connector(Base):
    __tablename__ = "connectors"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str]
    display_name: Mapped[str]
    kind: Mapped[str]
    transport: Mapped[str]
    endpoint: Mapped[str]
    auth_ref: Mapped[str | None]
    headers_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(default="down")
    capabilities: Mapped[list] = mapped_column(JSONB, default=list)
    discovered_tools: Mapped[list] = mapped_column(JSONB, default=list)
    enabled_tools: Mapped[list] = mapped_column(JSONB, default=list)
    last_error: Mapped[str | None]
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_checked_at: Mapped[datetime | None]
    created_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CostLedger(Base):
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    __tablename__ = "cost_ledger"
    job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    turn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    task_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    agent: Mapped[str]
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    model_tier: Mapped[str | None]
    model_name: Mapped[str | None]
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_cny: Mapped[object] = mapped_column(Numeric(18, 6), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ApiIdempotency(Base):
    __tablename__ = "api_idempotency"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    actor_id: Mapped[str]
    path: Mapped[str]
    key: Mapped[str]
    request_hash: Mapped[str]
    response_status: Mapped[int] = mapped_column(Integer)
    response_json: Mapped[dict | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Artifact(Base):
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    thread_id: Mapped[uuid.UUID | None]
    plan_id: Mapped[uuid.UUID | None]
    task_id: Mapped[uuid.UUID | None]
    task_run_id: Mapped[uuid.UUID | None]
    kind: Mapped[str]
    logical_id: Mapped[str]
    version: Mapped[int]
    is_current: Mapped[bool] = mapped_column(default=True)
    storage_uri: Mapped[str]
    mime: Mapped[str | None]
    size_bytes: Mapped[int | None]
    sha256: Mapped[str | None]
    created_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __tablename__ = "artifacts"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[uuid.UUID]
