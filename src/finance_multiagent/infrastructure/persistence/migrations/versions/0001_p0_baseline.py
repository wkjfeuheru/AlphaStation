"""Approved PostgreSQL baseline, applied as one transaction."""
import hashlib
from pathlib import Path

from alembic import op

revision = "0001_p0_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    sql_path = Path(__file__).with_suffix(".sql")
    sql = sql_path.read_text(encoding="utf-8")
    if hashlib.sha256(sql.encode()).hexdigest() != "808a2d69755badff40ab446df286474b3461b4e5fcb0af0e549d5573ee85ff5c":
        raise RuntimeError("Baseline SQL changed; add a new revision for schema changes")
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(sql)


def downgrade():
    raise RuntimeError("Restore the pre-baseline backup to reverse initial schema creation")
