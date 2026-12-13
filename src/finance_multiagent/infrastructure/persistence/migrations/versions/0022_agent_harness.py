"""Native JSON checkpoints; retain legacy tables for read-only audit/rollback."""
from alembic import op
import sqlalchemy as sa

revision = "0022_agent_harness"
down_revision = "0021_core_tools"
branch_labels = depends_on = None


def upgrade():
    op.create_table("agent_checkpoints", sa.Column("namespace", sa.String(512), primary_key=True),
                    sa.Column("revision", sa.Integer(), nullable=False),
                    sa.Column("state", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("agent_checkpoints")
