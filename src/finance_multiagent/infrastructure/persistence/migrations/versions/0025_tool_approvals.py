"""Frozen invocation approvals, independent of report publication approval."""
from alembic import op

revision = "0025_tool_approvals"
down_revision = "0024_memory_deletion"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE tool_approvals (
      id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
      user_id uuid NOT NULL REFERENCES users(id), plan_id uuid NOT NULL REFERENCES plans(id),
      task_id uuid REFERENCES tasks(id), plan_version integer NOT NULL, task_version integer,
      namespace text NOT NULL, logical_id text NOT NULL, identity_key text NOT NULL UNIQUE,
      signature text NOT NULL, tool text NOT NULL, arguments jsonb NOT NULL,
      status text NOT NULL CHECK(status IN ('pending','approved','rejected','expired','cancelled')),
      version integer NOT NULL, expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL,
      decided_at timestamptz, decided_by uuid REFERENCES users(id)
    );
    CREATE INDEX ix_tool_approval_pending ON tool_approvals(plan_id,status);
    ALTER TABLE pending_actions DROP CONSTRAINT pending_action_scope;
    ALTER TABLE pending_actions ADD CONSTRAINT pending_action_scope CHECK (
      (kind IN ('extend_budget','tool_approval') AND delivery_id IS NULL AND plan_id IS NOT NULL)
      OR (kind IN ('confirm_delivery','resolve_blocker','clarify_purpose') AND delivery_id IS NOT NULL AND plan_id IS NULL));
    """)


def downgrade():
    raise RuntimeError("retain tool approval decisions for audit and safe recovery")
