"""Record verified outcomes separately from conversation transport success."""
from alembic import op

revision = "0031_scheduled_outcomes"
down_revision = "0030_scheduled_tasks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE scheduling.task_runs
            ADD COLUMN outcome_json jsonb,
            DROP CONSTRAINT task_runs_status_check,
            ADD CONSTRAINT task_runs_status_check CHECK (status IN (
                'queued','running','waiting','succeeded','incomplete','failed','cancelled','skipped'));
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve scheduled execution outcomes")
