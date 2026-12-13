"""P1 serial per-thread turn execution and fenced worker claims."""
from alembic import op

revision = "0006_turn_leases"
down_revision = "0005_automations"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE turns ADD COLUMN lease_token uuid, ADD COLUMN steers jsonb NOT NULL DEFAULT '[]'")
    op.execute("DROP INDEX uq_turns_active")
    op.execute("CREATE UNIQUE INDEX uq_turns_running ON turns(thread_id) WHERE status='running'")
    op.execute("CREATE INDEX idx_turns_eligible ON turns(thread_id, seq) WHERE status IN ('queued','running')")


def downgrade():
    # Downgrade requires draining FIFO queues to the P0 single-active-turn invariant.
    op.execute("CREATE UNIQUE INDEX uq_turns_active ON turns(thread_id) WHERE status IN ('queued','running')")
    op.execute("DROP INDEX idx_turns_eligible")
    op.execute("DROP INDEX uq_turns_running")
    op.execute("ALTER TABLE turns DROP COLUMN steers, DROP COLUMN lease_token")

