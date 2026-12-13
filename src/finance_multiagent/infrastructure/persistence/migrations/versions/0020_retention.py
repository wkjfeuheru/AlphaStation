"""Record successful retirement in the same transaction as the checkpoint cleanup."""
from alembic import op

revision = "0020_retention"
down_revision = "0019_budget_actions"
branch_labels = depends_on = None


def upgrade():
    op.execute("CREATE TABLE retired_checkpoints (plan_id uuid PRIMARY KEY REFERENCES plans(id) ON DELETE CASCADE,"
               " retired_at timestamptz NOT NULL)")


def downgrade():
    op.drop_table("retired_checkpoints")
