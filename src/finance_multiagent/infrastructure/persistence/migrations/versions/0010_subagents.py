"""Persist role declarations on dispatch and scope instances to TaskRun."""
from alembic import op

revision = "0010_subagents"
down_revision = "0009_dynamic_planning"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE subagent_dispatches (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL, plan_id uuid NOT NULL,
      task_id uuid NOT NULL, task_version integer NOT NULL CHECK(task_version > 0),
      requested_by_run_id uuid NOT NULL, request_id text NOT NULL, request_hash text NOT NULL,
      role_id text NOT NULL, role_version text NOT NULL, role_fingerprint text NOT NULL,
      capability_grant jsonb NOT NULL, input_refs jsonb NOT NULL, goal text NOT NULL, expected_outputs jsonb NOT NULL,
      created_at timestamptz NOT NULL,
      UNIQUE(plan_id,request_id), UNIQUE(task_id,task_version),
      UNIQUE(workspace_id,plan_id,task_id,id),
      FOREIGN KEY(workspace_id,plan_id,task_id) REFERENCES tasks(workspace_id,plan_id,id),
      FOREIGN KEY(workspace_id,plan_id,requested_by_run_id) REFERENCES plan_runs(workspace_id,plan_id,id)
    );
    ALTER TABLE task_runs ADD CONSTRAINT uq_task_runs_task_scope UNIQUE(workspace_id,plan_id,task_id,id);
    CREATE TABLE subagent_instances (
      id uuid PRIMARY KEY, dispatch_id uuid NOT NULL, workspace_id uuid NOT NULL,
      plan_id uuid NOT NULL, task_id uuid NOT NULL, task_run_id uuid NOT NULL UNIQUE,
      parent_plan_run_id uuid NOT NULL, depth integer NOT NULL CHECK(depth = 1),
      effective_grant jsonb NOT NULL, loaded jsonb NOT NULL, created_at timestamptz NOT NULL,
      FOREIGN KEY(workspace_id,plan_id,task_id,dispatch_id)
        REFERENCES subagent_dispatches(workspace_id,plan_id,task_id,id),
      FOREIGN KEY(workspace_id,plan_id,task_id,task_run_id) REFERENCES task_runs(workspace_id,plan_id,task_id,id),
      FOREIGN KEY(workspace_id,plan_id,parent_plan_run_id) REFERENCES plan_runs(workspace_id,plan_id,id)
    );
    CREATE INDEX ix_subagent_instances_dispatch ON subagent_instances(dispatch_id,created_at);
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve role execution history")

