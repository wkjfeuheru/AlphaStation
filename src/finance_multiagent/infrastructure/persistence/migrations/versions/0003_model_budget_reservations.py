"""Persist in-flight model budget reservations."""

from alembic import op

revision = "0003_model_budget_reservations"
down_revision = "0002_workspace_name_unique"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE model_budget_reservations (
            id uuid PRIMARY KEY,
            scope text NOT NULL,
            task_run_id uuid,
            tier text NOT NULL,
            model_name text NOT NULL,
            price numeric NOT NULL CHECK (price >= 0),
            cost_cny numeric(18,6) NOT NULL CHECK (cost_cny >= 0),
            usage_unknown boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.create_index("idx_model_budget_scope", "model_budget_reservations", ["scope"])


def downgrade():
    op.drop_table("model_budget_reservations")
