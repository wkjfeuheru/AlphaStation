"""Durable memory deletion fences delayed publication and input replay."""
from alembic import op
import sqlalchemy as sa

revision = "0024_memory_deletion"
down_revision = "0023_program_calls"
branch_labels = depends_on = None


def upgrade():
    op.add_column("memory_publications", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table("memory_tombstones",
        sa.Column("logical_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id")),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM memory_tombstones LIMIT 1")).first():
        raise RuntimeError("memory deletion fences must be retained")
    op.drop_table("memory_tombstones")
    op.drop_column("memory_publications", "deleted_at")
