"""Allow internal transport for the workspace-files connector."""
from alembic import op

revision = "0004_internal_transport"
down_revision = "0003_model_budget_reservations"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE connectors DROP CONSTRAINT ck_connectors_transport")
    op.execute(
        "ALTER TABLE connectors ADD CONSTRAINT ck_connectors_transport "
        "CHECK (transport IN ('streamable_http', 'sse', 'internal'))"
    )


def downgrade():
    op.execute("UPDATE connectors SET transport = 'streamable_http' WHERE transport = 'internal'")
    op.execute("ALTER TABLE connectors DROP CONSTRAINT ck_connectors_transport")
    op.execute(
        "ALTER TABLE connectors ADD CONSTRAINT ck_connectors_transport "
        "CHECK (transport IN ('streamable_http', 'sse'))"
    )
