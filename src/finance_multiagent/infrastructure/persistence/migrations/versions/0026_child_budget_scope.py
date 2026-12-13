"""Attribute child holds to the shared execution ledger."""
from alembic import op

revision = "0026_child_budget_scope"
down_revision = "0025_tool_approvals"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE budget_entries ADD COLUMN task_id uuid")
    op.execute("CREATE INDEX ix_budget_entry_child ON budget_entries(plan_id,task_id,dimension)")


def downgrade():
    raise RuntimeError("child budget attribution must be retained for accounting")
