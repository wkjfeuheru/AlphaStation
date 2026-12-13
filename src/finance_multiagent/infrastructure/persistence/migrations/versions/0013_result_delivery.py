"""Add S6 immutable results, review, confirmation and delivery."""
from alembic import op

revision = "0013_result_delivery"
down_revision = "0012_research_knowledge"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE review_processes (
        id uuid PRIMARY KEY, plan_id uuid NOT NULL REFERENCES plans(id), logical_id uuid NOT NULL,
        parent_version_id uuid, requested_by uuid NOT NULL REFERENCES users(id),
        request_key text, request_hash text, max_cycles integer NOT NULL CHECK(max_cycles >= 0),
        cycles integer NOT NULL CHECK(cycles >= 0 AND cycles <= max_cycles),
        status text NOT NULL CHECK(status IN ('reviewing','repairing','blocked','passed','stopped')),
        created_at timestamptz NOT NULL, UNIQUE(id,plan_id,logical_id));
    CREATE UNIQUE INDEX uq_result_revision_receipt ON review_processes(logical_id,requested_by,request_key)
        WHERE request_key IS NOT NULL;
    CREATE TABLE result_versions (
        id uuid PRIMARY KEY, plan_id uuid NOT NULL, workspace_id uuid NOT NULL,
        plan_run_id uuid NOT NULL REFERENCES plan_runs(id), process_id uuid NOT NULL, logical_id uuid NOT NULL,
        parent_id uuid, version integer NOT NULL CHECK(version > 0), content_hash text NOT NULL,
        body jsonb NOT NULL, change_summary text, affected_sections jsonb NOT NULL, created_at timestamptz NOT NULL,
        FOREIGN KEY(workspace_id,plan_id) REFERENCES plans(workspace_id,id),
        FOREIGN KEY(process_id,plan_id,logical_id) REFERENCES review_processes(id,plan_id,logical_id),
        UNIQUE(logical_id,version), UNIQUE(logical_id,id),
        FOREIGN KEY(logical_id,parent_id) REFERENCES result_versions(logical_id,id));
    ALTER TABLE review_processes ADD FOREIGN KEY(logical_id,parent_version_id) REFERENCES result_versions(logical_id,id);
    CREATE INDEX ix_result_plan ON result_versions(plan_id,version DESC);
    CREATE TABLE review_runs (
        id uuid PRIMARY KEY, result_version_id uuid NOT NULL REFERENCES result_versions(id),
        cycle integer NOT NULL CHECK(cycle >= 0), role text NOT NULL CHECK(role IN ('hard','reviewer','risk')),
        rule_version text NOT NULL, status text NOT NULL CHECK(status IN ('pending','passed','blocked','failed')),
        task_id uuid REFERENCES tasks(id), task_run_id uuid REFERENCES task_runs(id),
        created_at timestamptz NOT NULL, UNIQUE(result_version_id,role));
    CREATE TABLE review_checks (
        id uuid PRIMARY KEY, review_run_id uuid NOT NULL REFERENCES review_runs(id),
        check_key text NOT NULL, outcome text NOT NULL CHECK(outcome IN ('passed','failed','unverifiable','not_applicable')),
        detail jsonb NOT NULL);
    CREATE INDEX ix_review_checks_run ON review_checks(review_run_id);
    CREATE TABLE review_findings (
        id uuid PRIMARY KEY, review_run_id uuid NOT NULL REFERENCES review_runs(id),
        severity text NOT NULL CHECK(severity IN ('blocker','suggestion')),
        location text NOT NULL, detail jsonb NOT NULL);
    CREATE INDEX ix_review_findings_run ON review_findings(review_run_id);
    CREATE TABLE delivery_records (
        id uuid PRIMARY KEY, result_version_id uuid NOT NULL REFERENCES result_versions(id),
        purpose text NOT NULL CHECK(purpose IN ('internal_research','external_publication','investment_decision')),
        required jsonb NOT NULL, status text NOT NULL CHECK(status IN ('incomplete','complete')),
        completed_at timestamptz, UNIQUE(result_version_id,purpose), UNIQUE(id,result_version_id,purpose));
    CREATE TABLE pending_actions (
        id uuid PRIMARY KEY, delivery_id uuid NOT NULL REFERENCES delivery_records(id), user_id uuid NOT NULL REFERENCES users(id),
        kind text NOT NULL CHECK(kind IN ('confirm_delivery','resolve_blocker','clarify_purpose')),
        status text NOT NULL CHECK(status IN ('pending','resolved','cancelled')),
        version integer NOT NULL CHECK(version > 0), detail jsonb NOT NULL, created_at timestamptz NOT NULL);
    CREATE UNIQUE INDEX uq_pending_delivery_action ON pending_actions(delivery_id,kind) WHERE status='pending';
    CREATE INDEX ix_pending_action_user ON pending_actions(user_id,status,created_at);
    CREATE TABLE pending_action_responses (
        id uuid PRIMARY KEY, action_id uuid NOT NULL REFERENCES pending_actions(id), action_version integer NOT NULL,
        actor_id uuid NOT NULL REFERENCES users(id), action text NOT NULL, payload jsonb NOT NULL,
        created_at timestamptz NOT NULL, UNIQUE(action_id,action_version));
    CREATE TABLE confirmations (
        id uuid PRIMARY KEY, delivery_id uuid NOT NULL UNIQUE, action_id uuid NOT NULL UNIQUE REFERENCES pending_actions(id),
        result_version_id uuid NOT NULL, content_hash text NOT NULL, purpose text NOT NULL,
        user_id uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL,
        FOREIGN KEY(delivery_id,result_version_id,purpose)
           REFERENCES delivery_records(id,result_version_id,purpose));
    CREATE TABLE result_exports (
        id uuid PRIMARY KEY, delivery_id uuid NOT NULL REFERENCES delivery_records(id),
        format text NOT NULL CHECK(format IN ('docx','pdf','xlsx','csv')), render_version text NOT NULL,
        status text NOT NULL CHECK(status IN ('pending','running','failed','succeeded')),
        attempt integer NOT NULL CHECK(attempt > 0), lease_token uuid, lease_until timestamptz,
        artifact_id uuid UNIQUE REFERENCES artifacts(id), filename text, metadata_json jsonb NOT NULL,
        error text, created_at timestamptz NOT NULL, ended_at timestamptz,
        UNIQUE(delivery_id,format,render_version));
    CREATE INDEX ix_result_export_queue ON result_exports(status,created_at);
    """)


def downgrade():
    op.execute("""
    DROP TABLE result_exports, confirmations, pending_action_responses, pending_actions, delivery_records,
        review_findings, review_checks, review_runs;
    ALTER TABLE review_processes DROP CONSTRAINT review_processes_logical_id_parent_version_id_fkey;
    DROP TABLE result_versions, review_processes;
    """)
