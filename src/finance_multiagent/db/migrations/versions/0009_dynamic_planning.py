"""Add versioned plans, route history and durable planning waits."""
from alembic import op

revision = "0009_dynamic_planning"
down_revision = "0008_execution_scope"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE plans DROP CONSTRAINT ck_plans_source, DROP CONSTRAINT ck_plans_source_template;
    ALTER TABLE plans ADD CONSTRAINT ck_plans_source CHECK(source IN ('workflow','direct','delegated','request')),
      ADD CONSTRAINT ck_plans_source_template CHECK((source='workflow') = (template_name IS NOT NULL));
    ALTER TABLE tasks DROP CONSTRAINT ck_tasks_kind, DROP CONSTRAINT ck_tasks_profile, DROP CONSTRAINT ck_tasks_waiting;
    ALTER TABLE tasks ADD CONSTRAINT ck_tasks_kind CHECK(kind IN ('agent','tool','job','gate','approval','ptc'));
    ALTER TABLE tasks ADD CONSTRAINT ck_tasks_profile CHECK(
      (kind='agent' AND (COALESCE(profile IN ('leader','data-research','domain-research','financial-analysis','review'),false)
       OR (profile IS NULL AND COALESCE(brief->>'role_id','') <> '')))
       OR (kind<>'agent' AND profile IS NULL)),
      ADD CONSTRAINT ck_tasks_waiting CHECK (waiting_reason IS NULL OR waiting_reason ~ '^[a-z][a-z0-9_]{0,79}$');
    ALTER TABLE plans ADD COLUMN execution_mode text
      CHECK (execution_mode IN ('direct','planning','ptc','hybrid')),
      ADD COLUMN route_decision_id uuid, ADD COLUMN orchestration jsonb;
    UPDATE plans SET execution_mode='direct' WHERE runtime_version=2 AND source='direct';
    CREATE TABLE route_decisions (
      id uuid PRIMARY KEY, plan_id uuid NOT NULL REFERENCES plans(id),
      plan_run_id uuid, previous_id uuid,
      decision jsonb NOT NULL, created_at timestamptz NOT NULL,
      UNIQUE(plan_id,id), FOREIGN KEY(plan_id,plan_run_id) REFERENCES plan_runs(plan_id,id),
      FOREIGN KEY(plan_id,previous_id) REFERENCES route_decisions(plan_id,id));
    ALTER TABLE plans ADD FOREIGN KEY(id,route_decision_id) REFERENCES route_decisions(plan_id,id);
    CREATE INDEX ix_route_decisions_plan ON route_decisions(plan_id,created_at);
    CREATE TABLE plan_changes (
      plan_id uuid NOT NULL REFERENCES plans(id), request_id text NOT NULL,
      base_version integer NOT NULL, new_version integer NOT NULL, command_hash text NOT NULL,
      command jsonb NOT NULL, outcome jsonb NOT NULL, created_at timestamptz NOT NULL,
      PRIMARY KEY(plan_id,request_id), UNIQUE(plan_id,new_version), CHECK(new_version=base_version+1));
    CREATE TABLE supplements (
      id uuid PRIMARY KEY, plan_id uuid NOT NULL REFERENCES plans(id),
      user_id uuid NOT NULL REFERENCES users(id), source_turn_id uuid REFERENCES turns(id),
      content text NOT NULL, file_refs jsonb NOT NULL, status text NOT NULL,
      applied_plan_version integer, created_at timestamptz NOT NULL,
      CHECK(status IN ('received','needs_clarification','applied','failed')));
    CREATE INDEX ix_supplements_plan ON supplements(plan_id,created_at);
    ALTER TABLE task_dependencies ADD COLUMN from_task_version integer NOT NULL DEFAULT 1,
      ADD COLUMN to_task_version integer NOT NULL DEFAULT 1;
    ALTER TABLE task_dependencies DROP CONSTRAINT pk_task_dependencies;
    ALTER TABLE task_dependencies ADD PRIMARY KEY(plan_id,from_task_id,to_task_id,plan_version);
    CREATE UNIQUE INDEX uq_dependencies_active ON task_dependencies(plan_id,from_task_id,to_task_id) WHERE active;
    ALTER TABLE task_runs ADD COLUMN late_output_ports jsonb;
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve planning history")

