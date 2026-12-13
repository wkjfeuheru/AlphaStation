"""Honor retention limits already recorded before source deadline propagation."""
from alembic import op

revision = "0016_source_deadlines"
down_revision = "0015_release_admission"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        WITH limits AS (
            SELECT a.provenance_id, min(least(
                CASE WHEN p.permissions->>'retention' = 'none' THEN p.created_at ELSE p.valid_until END,
                r.created_at + make_interval(days => (p.permissions->>'retention_days')::integer)
            )) AS deadline
            FROM provenance_access a JOIN provenance_records r ON r.id=a.provenance_id
            JOIN source_usage_policies saved ON saved.id=a.policy_id
            JOIN source_usage_policies p ON (p.workspace_id,p.source,p.tool)=(saved.workspace_id,saved.source,saved.tool)
                AND p.version >= saved.version
            WHERE a.state='available'
            GROUP BY a.provenance_id
        )
        UPDATE provenance_access a SET expires_at=limits.deadline FROM limits
        WHERE a.provenance_id=limits.provenance_id AND a.expires_at>limits.deadline
    """)


def downgrade():
    # Data-only correction. Extending a source license on downgrade would be incorrect.
    pass
