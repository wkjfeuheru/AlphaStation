"""Keep the memory layout of each bound workspace explicit across restarts."""
from alembic import op
import sqlalchemy as sa

revision = "0017_bound_memory"
down_revision = "0016_source_deadlines"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspaces", sa.Column("bound_memory_private", sa.Boolean(),
                                          nullable=False, server_default=sa.false()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspaces WHERE bound_memory_private)")):
        raise RuntimeError("Cannot drop the memory layout of active or archived private-memory bindings")
    op.drop_column("workspaces", "bound_memory_private")
