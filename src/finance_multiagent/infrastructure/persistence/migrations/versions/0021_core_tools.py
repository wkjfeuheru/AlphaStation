"""Persist core tools independently of a particular agent execution mode."""
from alembic import op

revision = "0021_core_tools"
down_revision = "0020_retention"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE workspace_tool_calls (
        id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
        scope text NOT NULL, call_key text NOT NULL, tool text NOT NULL,
        args_hash text NOT NULL, status text NOT NULL, execution_id uuid,
        state jsonb NOT NULL, result jsonb, created_at timestamptz NOT NULL,
        UNIQUE(workspace_id, scope, call_key))""")
    op.execute("CREATE INDEX ix_workspace_tool_pending ON workspace_tool_calls(workspace_id, status)")
    op.execute("""CREATE TABLE workspace_tool_files (
        workspace_id uuid NOT NULL REFERENCES workspaces(id), path text NOT NULL,
        sha256 text NOT NULL, provenance_ids jsonb NOT NULL, artifact_refs jsonb NOT NULL,
        updated_at timestamptz NOT NULL, PRIMARY KEY(workspace_id, path))""")
    op.execute("ALTER TABLE sandbox_executions DROP CONSTRAINT IF EXISTS sandbox_executions_language_check")
    op.execute("ALTER TABLE sandbox_executions ADD CONSTRAINT sandbox_executions_language_check "
               "CHECK(language IN ('javascript','python','bash'))")


def downgrade():
    op.execute("ALTER TABLE sandbox_executions DROP CONSTRAINT sandbox_executions_language_check")
    op.execute("ALTER TABLE sandbox_executions ADD CONSTRAINT sandbox_executions_language_check "
               "CHECK(language IN ('javascript','python'))")
    op.drop_table("workspace_tool_files")
    op.drop_table("workspace_tool_calls")
