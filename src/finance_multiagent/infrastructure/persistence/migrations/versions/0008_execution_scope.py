"""Preserve dependency history and enforce new execution ownership at the DB boundary."""
from alembic import op

revision = '0008_execution_scope'
down_revision = '0007_root_execution'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE task_dependencies ADD COLUMN active boolean NOT NULL DEFAULT true,
      ADD COLUMN plan_version integer NOT NULL DEFAULT 1;
    ALTER TABLE tasks ADD CONSTRAINT uq_tasks_workspace_id UNIQUE(workspace_id,id);
    ALTER TABLE task_runs ADD COLUMN plan_id uuid;
    UPDATE task_runs r SET plan_id=t.plan_id FROM tasks t WHERE r.task_id=t.id;
    ALTER TABLE task_runs ADD CONSTRAINT uq_task_runs_scope UNIQUE(workspace_id,plan_id,id),
      ADD CONSTRAINT fk_task_run_scope FOREIGN KEY(workspace_id,task_id) REFERENCES tasks(workspace_id,id) NOT VALID,
      ADD CONSTRAINT fk_task_run_root FOREIGN KEY(workspace_id,plan_id,plan_run_id)
        REFERENCES plan_runs(workspace_id,plan_id,id) NOT VALID;
    CREATE FUNCTION assign_task_run_plan() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.plan_id IS NULL THEN SELECT plan_id INTO NEW.plan_id FROM tasks WHERE id=NEW.task_id; END IF;
      IF NOT EXISTS (SELECT 1 FROM tasks WHERE id=NEW.task_id AND plan_id=NEW.plan_id AND workspace_id=NEW.workspace_id)
        THEN RAISE EXCEPTION 'task run ownership mismatch' USING ERRCODE='23503'; END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER task_run_plan BEFORE INSERT OR UPDATE OF plan_id,task_id,workspace_id ON task_runs
      FOR EACH ROW EXECUTE FUNCTION assign_task_run_plan();
    ALTER TABLE tool_invocations ADD CONSTRAINT fk_invocation_task_scope
      FOREIGN KEY(workspace_id,plan_id,task_run_id) REFERENCES task_runs(workspace_id,plan_id,id);
    ALTER TABLE provenance_records ADD CONSTRAINT fk_provenance_root_scope
      FOREIGN KEY(workspace_id,plan_id,plan_run_id) REFERENCES plan_runs(workspace_id,plan_id,id) NOT VALID,
      ADD CONSTRAINT ck_provenance_root_owner CHECK(plan_run_id IS NULL OR (plan_id IS NOT NULL AND task_run_id IS NULL)) NOT VALID;
    ALTER TABLE artifacts ADD CONSTRAINT fk_artifact_root_scope
      FOREIGN KEY(workspace_id,plan_id,plan_run_id) REFERENCES plan_runs(workspace_id,plan_id,id) NOT VALID,
      ADD CONSTRAINT ck_artifact_root_owner CHECK(plan_run_id IS NULL OR (plan_id IS NOT NULL AND task_run_id IS NULL AND task_id IS NULL)) NOT VALID;
    ALTER TABLE cost_ledger ADD CONSTRAINT fk_cost_root_scope
      FOREIGN KEY(workspace_id,plan_id,plan_run_id) REFERENCES plan_runs(workspace_id,plan_id,id) NOT VALID;
    """)


def downgrade():
    raise RuntimeError('Restore a verified copy; dropping dependency history is not an automatic rollback')
