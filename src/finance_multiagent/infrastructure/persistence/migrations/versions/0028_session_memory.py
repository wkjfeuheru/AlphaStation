"""Additive transcript archive and memory generation; execution tables unchanged."""
from alembic import op

revision = "0028_session_memory"
down_revision = "0027_research_roles"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE pending_actions DROP CONSTRAINT pending_action_scope;
    ALTER TABLE pending_actions ADD CONSTRAINT pending_action_scope CHECK (
      (kind IN ('extend_budget','tool_approval') AND delivery_id IS NULL AND plan_id IS NOT NULL)
      OR (kind IN ('confirm_delivery','resolve_blocker','clarify_purpose') AND delivery_id IS NOT NULL AND plan_id IS NULL)
      OR (kind='memory_confirmation' AND delivery_id IS NULL AND plan_id IS NULL));
    CREATE TABLE session_log_streams (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      seq bigint NOT NULL DEFAULT 0, archived_seq bigint NOT NULL DEFAULT 0,
      parts jsonb NOT NULL DEFAULT '[]', error text, retry_after timestamptz, updated_at timestamptz NOT NULL,
      CHECK (archived_seq >= 0 AND archived_seq <= seq));
    CREATE TABLE session_log_entries (
      id uuid PRIMARY KEY, stream_id uuid NOT NULL REFERENCES session_log_streams(id),
      seq bigint NOT NULL, body jsonb NOT NULL, UNIQUE(stream_id, seq));
    CREATE INDEX session_log_event_type ON session_log_entries((body->>'type'), seq);
    CREATE TABLE memory_generation_jobs (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      actor_id uuid NOT NULL REFERENCES users(id), stream_id uuid NOT NULL REFERENCES session_log_streams(id),
      source_id uuid NOT NULL, kind text NOT NULL CHECK(kind IN ('intent','distillation')),
      status text NOT NULL, progress jsonb NOT NULL DEFAULT '{}', attempts integer NOT NULL DEFAULT 0,
      calls integer NOT NULL DEFAULT 0, input_bytes bigint NOT NULL DEFAULT 0,
      lease_token uuid, lease_until timestamptz, available_at timestamptz NOT NULL,
      error text, created_at timestamptz NOT NULL, UNIQUE(kind, source_id));
    CREATE INDEX memory_generation_ready ON memory_generation_jobs(status, available_at);
    CREATE INDEX memory_generation_source ON memory_generation_jobs(source_id);
    CREATE TABLE memory_candidates (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      actor_id uuid NOT NULL REFERENCES users(id), stream_id uuid NOT NULL REFERENCES session_log_streams(id),
      source_id uuid NOT NULL, fingerprint text NOT NULL, origin text NOT NULL,
      content jsonb NOT NULL, confidence double precision NOT NULL CHECK(confidence BETWEEN 0 AND 1),
      status text NOT NULL, version integer NOT NULL DEFAULT 1, decision jsonb, publication_id uuid,
      expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL,
      UNIQUE(workspace_id, actor_id, fingerprint));
    CREATE INDEX memory_candidate_status ON memory_candidates(status, created_at);
    """)


def downgrade():
    raise RuntimeError("Transcript and consent history must be retained; restore a verified backup")
