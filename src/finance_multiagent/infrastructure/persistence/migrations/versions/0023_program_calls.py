"""Permit root-owned program calls without manufacturing graph Tasks."""
from alembic import op
import sqlalchemy as sa

revision = "0023_program_calls"
down_revision = "0022_agent_harness"
branch_labels = depends_on = None


def upgrade():
    op.alter_column("sandbox_executions", "task_id", nullable=True)
    op.add_column("sandbox_executions", sa.Column("plan_run_id", sa.Uuid(), nullable=True))
    op.alter_column("calculation_records", "task_run_id", nullable=True)
    op.add_column("calculation_records", sa.Column("plan_run_id", sa.Uuid(), nullable=True))
    # The old unnamed CHECK required every running sandbox to own a TaskRun.
    for constraint in sa.inspect(op.get_bind()).get_check_constraints("sandbox_executions"):
        if "task_run_id IS NOT NULL" in constraint["sqltext"]:
            op.drop_constraint(constraint["name"], "sandbox_executions", type_="check")
    op.create_check_constraint("ck_sandbox_run_owner", "sandbox_executions",
        "status NOT IN ('running','export_pending','succeeded') OR (task_run_id IS NOT NULL OR plan_run_id IS NOT NULL)")
    op.create_check_constraint("ck_sandbox_owner_kind", "sandbox_executions",
        "(task_id IS NOT NULL AND plan_run_id IS NULL) OR (task_id IS NULL AND plan_run_id IS NOT NULL AND task_run_id IS NULL)")
    for table in ("sandbox_executions", "calculation_records"):
        op.create_foreign_key("fk_" + table + "_root", table, "plan_runs",
            ["workspace_id", "plan_id", "plan_run_id"], ["workspace_id", "plan_id", "id"])
    op.create_index("ix_sandbox_root_logical", "sandbox_executions", ["plan_id", "logical_id"])


def downgrade():
    # Removing root ownership would corrupt existing root program history.
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT 1 FROM sandbox_executions WHERE task_id IS NULL LIMIT 1")).first():
        raise RuntimeError("archive root program executions before downgrade")
    op.drop_index("ix_sandbox_root_logical", table_name="sandbox_executions")
    for table in ("sandbox_executions", "calculation_records"):
        op.drop_constraint("fk_" + table + "_root", table, type_="foreignkey")
    op.drop_constraint("ck_sandbox_owner_kind", "sandbox_executions", type_="check")
    op.drop_constraint("ck_sandbox_run_owner", "sandbox_executions", type_="check")
    op.create_check_constraint("ck_sandbox_task_run", "sandbox_executions",
        "status NOT IN ('running','export_pending','succeeded') OR task_run_id IS NOT NULL")
    op.drop_column("calculation_records", "plan_run_id")
    op.alter_column("calculation_records", "task_run_id", nullable=False)
    op.drop_column("sandbox_executions", "plan_run_id")
    op.alter_column("sandbox_executions", "task_id", nullable=False)
