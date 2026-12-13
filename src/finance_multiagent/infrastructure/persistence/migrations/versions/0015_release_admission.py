"""Persist the operator-controlled release admission state."""
from alembic import op

revision = "0015_release_admission"
down_revision = "0014_application_events"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE release_admission (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            mode text NOT NULL CHECK (mode IN ('open', 'draining', 'sealed')),
            version bigint NOT NULL CHECK (version > 0),
            changed_at timestamptz NOT NULL
        );
        INSERT INTO release_admission (mode, version, changed_at)
            VALUES ('open', 1, clock_timestamp());
        CREATE TABLE release_research_holds (
            plan_id uuid PRIMARY KEY REFERENCES plans(id) ON DELETE CASCADE,
            held_at timestamptz NOT NULL
        );
    """)


def downgrade():
    op.execute("DROP TABLE release_research_holds")
    op.execute("DROP TABLE release_admission")
