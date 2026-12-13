"""Retire the domain profile; research workflows use current role definitions."""
from alembic import op

revision = "0027_research_roles"
down_revision = "0026_child_budget_scope"
branch_labels = None
depends_on = None


def upgrade():
    # Preserve immutable historical rows. NOT VALID still checks every new or
    # updated row; retired tasks cannot resume by silently changing their role.
    op.execute("""
    ALTER TABLE tasks DROP CONSTRAINT ck_tasks_profile;
    ALTER TABLE tasks ADD CONSTRAINT ck_tasks_profile CHECK(
      (kind='agent' AND (COALESCE(profile IN
        ('leader','data-research','financial-analysis','review','industry_analyst','financial_analyst'),false)
        OR (profile IS NULL AND COALESCE(brief->>'role_id','') <> '')))
      OR (kind<>'agent' AND profile IS NULL)) NOT VALID;
    """)


def downgrade():
    raise RuntimeError("Restore a verified backup to preserve research role history")
