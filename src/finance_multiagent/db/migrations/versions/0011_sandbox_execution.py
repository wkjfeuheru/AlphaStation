"""Add isolated code execution records without rewriting historical runs."""
from alembic import op

revision = "0011_sandbox_execution"
down_revision = "0010_subagents"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE sandbox_executions (
      id uuid PRIMARY KEY,
      workspace_id uuid NOT NULL, plan_id uuid NOT NULL, task_id uuid NOT NULL,
      task_version integer NOT NULL CHECK (task_version > 0),
      task_run_id uuid, parent_id uuid,
      logical_id text NOT NULL,
      language text NOT NULL CHECK (language IN ('javascript','python')),
      status text NOT NULL CHECK (status IN ('queued','reserved','running','export_pending',
                                             'succeeded','failed','cancelled','interrupted')),
      slots integer NOT NULL CHECK (slots BETWEEN 0 AND 2),
      code_hash text NOT NULL, stage_hash text NOT NULL, source_ref jsonb NOT NULL,
      configuration jsonb NOT NULL, result jsonb, error text,
      queued_at timestamptz NOT NULL, queue_deadline timestamptz NOT NULL,
      started_at timestamptz, deadline timestamptz, ended_at timestamptz, retry_after timestamptz,
      UNIQUE(workspace_id,plan_id,task_id,id),
      CHECK (parent_id IS NULL OR (language = 'python' AND slots = 0 AND parent_id != id)),
      CHECK (parent_id IS NOT NULL OR slots > 0),
      CHECK (status NOT IN ('running','export_pending','succeeded') OR task_run_id IS NOT NULL),
      FOREIGN KEY(workspace_id,plan_id,task_id) REFERENCES tasks(workspace_id,plan_id,id),
      FOREIGN KEY(workspace_id,plan_id,task_id,task_run_id) REFERENCES task_runs(workspace_id,plan_id,task_id,id),
      FOREIGN KEY(workspace_id,plan_id,task_id,parent_id) REFERENCES sandbox_executions(workspace_id,plan_id,task_id,id)
    );
    CREATE INDEX ix_sandbox_execution_task ON sandbox_executions(task_id,task_version,logical_id,queued_at DESC);
    CREATE INDEX ix_sandbox_execution_run ON sandbox_executions(task_run_id);
    CREATE INDEX ix_sandbox_execution_active ON sandbox_executions(status,queued_at,id)
      WHERE status IN ('queued','reserved','running','export_pending');
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve sandbox execution history")
