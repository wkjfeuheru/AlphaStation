"""Replace rule-specific automations without touching public.task_runs."""
from alembic import op

revision = "0030_scheduled_tasks"
down_revision = "0029_workspace_memory"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        LOCK TABLE automations, jobs IN SHARE ROW EXCLUSIVE MODE;
        DO $$ BEGIN
          IF EXISTS (SELECT FROM jobs WHERE kind='automation' AND status IN ('queued','running'))
             OR EXISTS (SELECT FROM outbox WHERE topic='automation.dispatch' AND status='pending') THEN
            RAISE EXCEPTION 'Drain pending automation jobs and dispatch events before upgrade';
          END IF;
        END $$;
        CREATE SCHEMA scheduling;
        ALTER TABLE automations RENAME TO legacy_automations;
        CREATE FUNCTION scheduling.protect_archive() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Legacy automation archive is read-only';
        END $$;
        CREATE TRIGGER frozen_automations BEFORE INSERT OR UPDATE OR DELETE ON legacy_automations
          FOR EACH ROW EXECUTE FUNCTION scheduling.protect_archive();
        CREATE TRIGGER frozen_automation_jobs BEFORE UPDATE OR DELETE ON jobs
          FOR EACH ROW WHEN (OLD.kind='automation') EXECUTE FUNCTION scheduling.protect_archive();
        ALTER TABLE jobs ADD CONSTRAINT no_new_automation_jobs CHECK (kind <> 'automation') NOT VALID;

        CREATE TABLE scheduling.scheduled_tasks (
          id uuid PRIMARY KEY,
          workspace_id uuid NOT NULL REFERENCES public.workspaces(id),
          owner_id uuid NOT NULL REFERENCES public.users(id),
          name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
          instructions text NOT NULL CHECK (length(trim(instructions)) BETWEEN 1 AND 10000),
          status text NOT NULL CHECK (status IN ('draft','active','paused','completed')),
          schedule_type text NOT NULL CHECK (schedule_type IN ('once','daily','weekdays','weekly','monthly')),
          schedule_config jsonb NOT NULL,
          timezone text NOT NULL DEFAULT 'Asia/Shanghai',
          end_type text NOT NULL CHECK (end_type IN ('never','date','count')),
          end_at timestamptz, max_runs integer CHECK (max_runs > 0),
          run_count integer NOT NULL DEFAULT 0 CHECK (run_count >= 0),
          next_run_at timestamptz, last_run_at timestamptz,
          last_run_id uuid, last_run_status text,
          version integer NOT NULL DEFAULT 1,
          created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL, deleted_at timestamptz,
          CHECK ((end_type='date') = (end_at IS NOT NULL)),
          CHECK ((end_type='count') = (max_runs IS NOT NULL)),
          CHECK ((status='active' AND deleted_at IS NULL) = (next_run_at IS NOT NULL))
        );
        CREATE INDEX scheduled_due ON scheduling.scheduled_tasks(next_run_at,id)
          WHERE status='active' AND deleted_at IS NULL;
        CREATE INDEX scheduled_workspace ON scheduling.scheduled_tasks(workspace_id,id) WHERE deleted_at IS NULL;

        CREATE TABLE scheduling.task_runs (
          id uuid PRIMARY KEY,
          scheduled_task_id uuid NOT NULL REFERENCES scheduling.scheduled_tasks(id),
          workspace_id uuid NOT NULL REFERENCES public.workspaces(id),
          trigger_type text NOT NULL CHECK (trigger_type IN ('scheduled','manual')),
          scheduled_at timestamptz NOT NULL,
          status text NOT NULL CHECK (status IN ('queued','running','waiting','succeeded','failed','cancelled','skipped')),
          task_snapshot jsonb NOT NULL,
          thread_id uuid UNIQUE REFERENCES public.threads(id),
          turn_id uuid UNIQUE REFERENCES public.turns(id),
          idempotency_key text NOT NULL,
          error_code text, error_message text,
          created_at timestamptz NOT NULL, started_at timestamptz, ended_at timestamptz,
          UNIQUE(scheduled_task_id,idempotency_key),
          CHECK ((status='skipped') = (turn_id IS NULL) AND (thread_id IS NULL) = (turn_id IS NULL))
        );
        CREATE INDEX scheduled_history ON scheduling.task_runs(scheduled_task_id,id);
        CREATE UNIQUE INDEX scheduled_open ON scheduling.task_runs(scheduled_task_id)
          WHERE status IN ('queued','running','waiting');
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve scheduled conversations and run history")
