"""Add S5 context, memory, evidence and asset contracts."""
from alembic import op

revision = "0012_research_knowledge"
down_revision = "0011_sandbox_execution"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE files ADD CONSTRAINT uq_files_evidence_scope UNIQUE(workspace_id,id);
    ALTER TABLE provenance_records ADD CONSTRAINT uq_provenance_evidence_scope UNIQUE(workspace_id,id);
    ALTER TABLE provenance_records DROP CONSTRAINT ck_prov_status;
    ALTER TABLE provenance_records ADD CONSTRAINT ck_prov_status CHECK(status IN ('ok','error','empty','unavailable'));

    CREATE TABLE research_context_snapshots (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL,
      run_kind text NOT NULL CHECK(run_kind IN ('plan','task')), run_id uuid NOT NULL, state_hash text NOT NULL,
      payload jsonb NOT NULL, status text NOT NULL CHECK(status IN ('ready','rebuilt','overflow')),
      created_at timestamptz NOT NULL, UNIQUE(run_kind,run_id,state_hash,status),
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id)
    );
    CREATE INDEX ix_context_plan ON research_context_snapshots(plan_id,created_at DESC);
    CREATE TABLE structured_memories (
      id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
      logical_id uuid NOT NULL, revision integer NOT NULL CHECK(revision > 0),
      content jsonb NOT NULL, source_event_id uuid NOT NULL UNIQUE, current boolean NOT NULL,
      created_at timestamptz NOT NULL, UNIQUE(logical_id,revision)
    );
    CREATE UNIQUE INDEX uq_current_structured_memory ON structured_memories(logical_id) WHERE current;
    CREATE INDEX ix_structured_memory_user ON structured_memories(user_id,created_at DESC);

    CREATE TABLE memory_write_jobs (
      id uuid PRIMARY KEY, source_event_id uuid NOT NULL UNIQUE, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      actor_id uuid NOT NULL REFERENCES users(id), logical_id uuid NOT NULL, expected_revision integer NOT NULL CHECK(expected_revision >= 0),
      payload jsonb NOT NULL, payload_hash text NOT NULL, status text NOT NULL
        CHECK(status IN ('pending','running','published','failed')),
      attempts integer NOT NULL CHECK(attempts >= 0), available_at timestamptz NOT NULL,
      lease_until timestamptz, error text, created_at timestamptz NOT NULL
    );
    CREATE INDEX ix_memory_jobs_ready ON memory_write_jobs(status,available_at);
    CREATE TABLE memory_publications (
      logical_id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      revision integer NOT NULL CHECK(revision > 0), point_id uuid NOT NULL UNIQUE,
      collection text NOT NULL, updated_at timestamptz NOT NULL
    );
    CREATE INDEX ix_memory_heads_workspace ON memory_publications(workspace_id,updated_at DESC);

    CREATE TABLE source_usage_policies (
      id uuid PRIMARY KEY, source text NOT NULL, tool text NOT NULL, version integer NOT NULL CHECK(version > 0),
      workspace_id uuid NOT NULL REFERENCES workspaces(id), basis text NOT NULL, permissions jsonb NOT NULL,
      created_at timestamptz NOT NULL, valid_until timestamptz NOT NULL,
      UNIQUE(workspace_id,source,tool,version), UNIQUE(workspace_id,id)
    );
    CREATE TABLE provenance_access (
      provenance_id uuid PRIMARY KEY, policy_id uuid NOT NULL, workspace_id uuid NOT NULL, expires_at timestamptz NOT NULL,
      state text NOT NULL CHECK(state IN ('available','expired','purged')),
      FOREIGN KEY(workspace_id,provenance_id) REFERENCES provenance_records(workspace_id,id),
      FOREIGN KEY(workspace_id,policy_id) REFERENCES source_usage_policies(workspace_id,id)
    );
    CREATE INDEX ix_provenance_access_expires ON provenance_access(expires_at) WHERE state = 'available';

    CREATE TABLE processing_records (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL, file_id uuid NOT NULL,
      input_hash text NOT NULL, parser_version text NOT NULL, status text NOT NULL,
      created_at timestamptz NOT NULL, UNIQUE(plan_id,file_id,input_hash,parser_version),
      UNIQUE(workspace_id,plan_id,file_id,id),
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
      FOREIGN KEY(workspace_id,file_id) REFERENCES files(workspace_id,id)
    );
    CREATE TABLE evidence_items (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id), plan_id uuid,
      provenance_id uuid, file_id uuid, processing_id uuid, ordinal integer NOT NULL, metadata jsonb NOT NULL,
      created_at timestamptz NOT NULL, UNIQUE(provenance_id,ordinal), UNIQUE(processing_id,ordinal),
      CHECK((provenance_id IS NOT NULL AND processing_id IS NULL AND file_id IS NULL)
         OR (provenance_id IS NULL AND processing_id IS NOT NULL AND file_id IS NOT NULL AND plan_id IS NOT NULL)),
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
      FOREIGN KEY(workspace_id,provenance_id) REFERENCES provenance_records(workspace_id,id),
      FOREIGN KEY(workspace_id,file_id) REFERENCES files(workspace_id,id),
      FOREIGN KEY(workspace_id,plan_id,file_id,processing_id) REFERENCES processing_records(workspace_id,plan_id,file_id,id)
    );
    CREATE INDEX ix_evidence_plan ON evidence_items(plan_id,created_at);
    CREATE INDEX ix_evidence_file ON evidence_items(file_id) WHERE file_id IS NOT NULL;
    CREATE TABLE calculation_records (
      execution_id uuid PRIMARY KEY REFERENCES sandbox_executions(id),
      workspace_id uuid NOT NULL, plan_id uuid NOT NULL, task_run_id uuid NOT NULL,
      metadata jsonb NOT NULL, created_at timestamptz NOT NULL,
      FOREIGN KEY(workspace_id,plan_id,task_run_id) REFERENCES task_runs(workspace_id,plan_id,id)
    );
    CREATE TABLE research_file_bindings (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL, file_id uuid NOT NULL,
      file_hash text NOT NULL, detached_at timestamptz, created_at timestamptz NOT NULL,
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
      FOREIGN KEY(workspace_id,file_id) REFERENCES files(workspace_id,id)
    );
    CREATE UNIQUE INDEX uq_active_research_file ON research_file_bindings(plan_id,file_id) WHERE detached_at IS NULL;
    CREATE TABLE knowledge_assets (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, file_id uuid NOT NULL, file_hash text NOT NULL,
      created_by uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL, archived_at timestamptz,
      FOREIGN KEY(workspace_id,file_id) REFERENCES files(workspace_id,id)
    );
    CREATE UNIQUE INDEX uq_active_knowledge_file ON knowledge_assets(workspace_id,file_id) WHERE archived_at IS NULL;
    CREATE TABLE knowledge_cleanup_jobs (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id), kind text NOT NULL,
      target_id uuid NOT NULL, state text NOT NULL CHECK(state IN ('pending','blocked','succeeded','failed')),
      progress jsonb NOT NULL, available_at timestamptz NOT NULL, attempts integer NOT NULL,
      error text, created_at timestamptz NOT NULL, UNIQUE(kind,target_id)
    );
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve evidence and memory history")
