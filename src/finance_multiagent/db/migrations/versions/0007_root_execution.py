"""Additive root execution identities. Historical tasks and evidence remain intact."""
from alembic import op

revision = '0007_root_execution'
down_revision = '0006_turn_leases'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE plans ADD COLUMN runtime_version integer NOT NULL DEFAULT 1,
      ADD COLUMN execution_status text,
      ADD COLUMN current_plan_run_id uuid,
      ADD COLUMN lease_epoch bigint NOT NULL DEFAULT 0,
      ADD COLUMN event_seq bigint NOT NULL DEFAULT 0,
      ADD COLUMN active_since timestamptz,
      ADD COLUMN active_ms bigint NOT NULL DEFAULT 0,
      ADD COLUMN root_spec jsonb,
      ADD CONSTRAINT uq_plans_scope UNIQUE(workspace_id,id);
    UPDATE plans p SET event_seq=coalesce((SELECT max(seq) FROM plan_events e WHERE e.plan_id=p.id),0);
    ALTER TABLE plans ADD CONSTRAINT ck_root_status CHECK (execution_status IS NULL OR
      execution_status IN ('PENDING','RUNNING','WAITING','RECOVERING','CANCELLING','SUCCEEDED','FAILED','CANCELLED'));
    CREATE TABLE plan_runs (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL,
      attempt integer NOT NULL, expected_plan_version integer NOT NULL,
      status text NOT NULL CHECK(status IN ('created','running','waiting','interrupted','succeeded','failed','cancelled')),
      lease_token uuid NOT NULL, lease_epoch bigint NOT NULL,
      lease_expires_at timestamptz, heartbeat_at timestamptz, supersedes_run_id uuid,
      resolved_inputs jsonb NOT NULL DEFAULT '{}', input_fingerprint text NOT NULL,
      effective_grant jsonb NOT NULL DEFAULT '{}', tool_surface_hash text, skill_binding jsonb,
      checkpoint_id text, output_ports jsonb, usage_json jsonb, error text,
      started_at timestamptz, ended_at timestamptz, created_at timestamptz NOT NULL,
      UNIQUE(plan_id,attempt), UNIQUE(workspace_id,plan_id,id), UNIQUE(plan_id,id),
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
      FOREIGN KEY(plan_id,supersedes_run_id) REFERENCES plan_runs(plan_id,id));
    ALTER TABLE plans ADD CONSTRAINT fk_plan_current_run FOREIGN KEY(id,current_plan_run_id)
      REFERENCES plan_runs(plan_id,id) DEFERRABLE INITIALLY DEFERRED;
    ALTER TABLE tasks ADD COLUMN task_version integer NOT NULL DEFAULT 1,
      ADD COLUMN logical_step_id uuid, ADD COLUMN replaces_task_id uuid, ADD COLUMN correction_reason text,
      ADD CONSTRAINT uq_tasks_scope UNIQUE(workspace_id,plan_id,id),
      ADD CONSTRAINT uq_tasks_plan_id UNIQUE(plan_id,id),
      ADD CONSTRAINT fk_tasks_scope FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id) NOT VALID,
      ADD CONSTRAINT fk_task_replacement FOREIGN KEY(plan_id,replaces_task_id) REFERENCES tasks(plan_id,id),
      ADD CONSTRAINT ck_task_replacement CHECK(replaces_task_id IS NULL OR replaces_task_id<>id);
    ALTER TABLE tasks DROP CONSTRAINT ck_tasks_status;
    ALTER TABLE tasks ADD CONSTRAINT ck_tasks_status CHECK(status IN
      ('PENDING','READY','RUNNING','RETRYING','WAITING','RECOVERING','CANCELLING','SUCCEEDED','FAILED','CANCELLED'));
    ALTER TABLE task_runs ADD COLUMN plan_run_id uuid REFERENCES plan_runs(id),
      ADD COLUMN task_version integer NOT NULL DEFAULT 1, ADD COLUMN lease_token uuid,
      ADD COLUMN lease_epoch bigint NOT NULL DEFAULT 0, ADD COLUMN supersedes_run_id uuid REFERENCES task_runs(id);
    ALTER TABLE task_runs DROP CONSTRAINT ck_task_runs_status;
    ALTER TABLE task_runs ADD CONSTRAINT ck_task_runs_status CHECK(status IN
      ('created','running','waiting','interrupted','succeeded','failed','cancelled'));
    CREATE TABLE tool_invocations (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL,
      plan_run_id uuid, task_run_id uuid REFERENCES task_runs(id), logical_call_id text NOT NULL,
      attempt integer NOT NULL DEFAULT 1, tool text NOT NULL, params_hash text NOT NULL,
      status text NOT NULL CHECK(status IN ('running','succeeded','failed','unknown')),
      result jsonb, provenance_ids jsonb NOT NULL DEFAULT '[]', error text,
      created_at timestamptz NOT NULL, completed_at timestamptz,
      CHECK((plan_run_id IS NULL) <> (task_run_id IS NULL)),
      UNIQUE(plan_id,logical_call_id,attempt),
      FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
      FOREIGN KEY(workspace_id,plan_id,plan_run_id) REFERENCES plan_runs(workspace_id,plan_id,id));
    CREATE TABLE recovery_contexts (
      id uuid PRIMARY KEY, plan_id uuid NOT NULL, plan_run_id uuid NOT NULL UNIQUE,
      plan_version integer NOT NULL, checkpoint_ref jsonb NOT NULL,
      unresolved_call_ids jsonb NOT NULL, created_at timestamptz NOT NULL,
      FOREIGN KEY(plan_id,plan_run_id) REFERENCES plan_runs(plan_id,id));
    CREATE TABLE event_receipts (
      consumer_id text NOT NULL, event_id uuid NOT NULL REFERENCES plan_events(id),
      processed_at timestamptz NOT NULL, PRIMARY KEY(consumer_id,event_id));
    CREATE TABLE budget_accounts (
      plan_id uuid NOT NULL REFERENCES plans(id), dimension text NOT NULL,
      limit_amount numeric(24,6), closure_reserve numeric(24,6) NOT NULL DEFAULT 0,
      held numeric(24,6) NOT NULL DEFAULT 0, spent numeric(24,6) NOT NULL DEFAULT 0,
      version integer NOT NULL DEFAULT 1, PRIMARY KEY(plan_id,dimension),
      CHECK(held>=0 AND spent>=0 AND closure_reserve>=0),
      CHECK(limit_amount IS NULL OR limit_amount>=closure_reserve));
    CREATE TABLE budget_entries (
      plan_id uuid NOT NULL, dimension text NOT NULL, identity text NOT NULL,
      held numeric(24,6) NOT NULL, amount numeric(24,6), status text NOT NULL,
      closure boolean NOT NULL, created_at timestamptz NOT NULL,
      PRIMARY KEY(plan_id,dimension,identity),
      FOREIGN KEY(plan_id,dimension) REFERENCES budget_accounts(plan_id,dimension));
    ALTER TABLE provenance_records ADD COLUMN plan_run_id uuid REFERENCES plan_runs(id),
      ADD COLUMN invocation_id uuid REFERENCES tool_invocations(id);
    ALTER TABLE artifacts ADD COLUMN plan_run_id uuid REFERENCES plan_runs(id);
    ALTER TABLE cost_ledger ADD COLUMN plan_run_id uuid REFERENCES plan_runs(id);
    ALTER TABLE model_budget_reservations ADD COLUMN plan_run_id uuid REFERENCES plan_runs(id);
    CREATE INDEX idx_root_runnable ON plans(execution_status,updated_at) WHERE runtime_version=2;
    CREATE INDEX idx_root_lease ON plan_runs(lease_expires_at) WHERE status='running';
    CREATE INDEX idx_invocations_unresolved ON tool_invocations(plan_id,status) WHERE status IN ('running','unknown');
    """)


def downgrade():
    raise RuntimeError('S1 downgrade requires an audited restore/cutover; automatic DROP would lose execution records')
