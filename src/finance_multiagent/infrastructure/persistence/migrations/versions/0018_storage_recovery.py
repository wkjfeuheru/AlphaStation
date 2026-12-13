"""Persist external cleanup independently of deleted workspaces and sandbox runs."""
from alembic import op

revision = "0018_storage_recovery"
down_revision = "0017_bound_memory"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE storage_reclamations (
            target_id uuid NOT NULL, kind text NOT NULL CHECK
                (kind IN ('sandbox','workspace_files','workspace_objects','workspace_checkpoints')),
            manifest jsonb NOT NULL DEFAULT '{}', attempts integer NOT NULL DEFAULT 0,
            due_at timestamptz NOT NULL DEFAULT now(), last_error text,
            PRIMARY KEY (target_id, kind)
        );
        CREATE INDEX ix_storage_reclamation_due ON storage_reclamations(due_at);
        INSERT INTO storage_reclamations(target_id,kind)
            SELECT id,'sandbox' FROM sandbox_executions WHERE status IN ('succeeded','failed','interrupted','cancelled');
        CREATE INDEX ix_root_schedule_candidates ON plans(execution_status,id)
            WHERE runtime_version=2 AND execution_status IN ('RUNNING','CANCELLING','WAITING','PENDING');
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM storage_reclamations) THEN
                RAISE EXCEPTION 'Pending storage reclamations must finish before downgrade';
            END IF;
        END $$;
        DROP INDEX ix_root_schedule_candidates;
        DROP TABLE storage_reclamations;
    """)
