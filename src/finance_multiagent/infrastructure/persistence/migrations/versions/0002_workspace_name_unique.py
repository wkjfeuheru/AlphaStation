"""Add a global unique constraint on workspace names, including archived rows."""
from alembic import op
from sqlalchemy import text

from finance_multiagent.db.workspace_names import DUPLICATE_SQL, format_duplicate_workspace_names

revision = "0002_workspace_name_unique"
down_revision = "0001_p0_baseline"
branch_labels = None
depends_on = None


def upgrade():
    rows = op.get_bind().execute(text(DUPLICATE_SQL)).fetchall()
    message = format_duplicate_workspace_names(rows)
    if message:
        raise RuntimeError(
            "Duplicate workspace names block unique constraint; not renamed: " + message
        )
    op.create_unique_constraint("uq_workspaces_name", "workspaces", ["name"])


def downgrade():
    op.drop_constraint("uq_workspaces_name", "workspaces", type_="unique")
