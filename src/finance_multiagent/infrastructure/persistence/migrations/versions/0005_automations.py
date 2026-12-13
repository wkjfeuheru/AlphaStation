"""Durable research schedules and uniquely claimed automation runs."""
from alembic import op

revision = "0005_automations"
down_revision = "0004_internal_transport"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE automations (
            id uuid PRIMARY KEY,
            workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            name text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('daily_news','close_summary','price_alert','important_news')),
            status text NOT NULL CHECK (status IN ('draft','active','paused')),
            schedule_cron text NOT NULL,
            timezone text NOT NULL DEFAULT 'Asia/Shanghai',
            instructions text NOT NULL DEFAULT '',
            rule jsonb NOT NULL DEFAULT '{}',
            state jsonb NOT NULL DEFAULT '{}',
            version integer NOT NULL DEFAULT 1,
            next_run_at timestamptz,
            last_run_id uuid,
            last_run_status text,
            last_run_at timestamptz,
            deleted_at timestamptz,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_automations_due ON automations(next_run_at,id) WHERE status='active' AND deleted_at IS NULL")
    op.execute("CREATE INDEX idx_automations_workspace ON automations(workspace_id,id) WHERE deleted_at IS NULL")
    op.execute("CREATE INDEX idx_cost_ledger_job ON cost_ledger(job_id) WHERE job_id IS NOT NULL")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT ck_jobs_kind")
    op.execute("""
        ALTER TABLE jobs
        ADD CONSTRAINT ck_jobs_kind CHECK (kind IN ('etl','factor','backtest','automation')),
        ADD COLUMN automation_id uuid REFERENCES automations(id) ON DELETE CASCADE,
        ADD COLUMN scheduled_at timestamptz,
        ADD COLUMN lease_token uuid,
        ADD COLUMN result_json jsonb,
        ADD CONSTRAINT ck_jobs_automation CHECK (
            (kind = 'automation') = (automation_id IS NOT NULL AND scheduled_at IS NOT NULL)
        )
    """)
    op.execute("CREATE UNIQUE INDEX uq_automation_open_run ON jobs(automation_id) WHERE automation_id IS NOT NULL AND status IN ('queued','running')")
    op.execute("CREATE INDEX idx_automation_runs ON jobs(automation_id,id) WHERE automation_id IS NOT NULL")


def downgrade():
    op.execute("DROP INDEX idx_cost_ledger_job")
    op.execute("DELETE FROM jobs WHERE kind='automation'")
    op.execute("DROP INDEX idx_automation_runs")
    op.execute("DROP INDEX uq_automation_open_run")
    op.execute("""
        ALTER TABLE jobs DROP CONSTRAINT ck_jobs_automation, DROP CONSTRAINT ck_jobs_kind,
        DROP COLUMN result_json, DROP COLUMN lease_token, DROP COLUMN scheduled_at, DROP COLUMN automation_id,
        ADD CONSTRAINT ck_jobs_kind CHECK (kind IN ('etl','factor','backtest'))
    """)
    op.drop_table("automations")

