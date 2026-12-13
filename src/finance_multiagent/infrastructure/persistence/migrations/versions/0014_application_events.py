"""Preserve historical notices while adding user event replay and preferences."""
from alembic import op

revision = "0014_application_events"
down_revision = "0013_result_delivery"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE notifications ADD COLUMN category text;
    ALTER TABLE notifications ADD COLUMN source_event_id uuid;
    CREATE TABLE notification_events (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
        seq bigint NOT NULL CHECK(seq > 0), notification_id uuid REFERENCES notifications(id) ON DELETE CASCADE,
        type text NOT NULL CHECK(type IN ('notification.created','notification.updated')),
        payload jsonb NOT NULL, created_at timestamptz NOT NULL, UNIQUE(user_id, seq)
    );
    INSERT INTO notification_events(id,user_id,seq,notification_id,type,payload,created_at)
        SELECT id,user_id,user_seq,id,'notification.created','{}'::jsonb,created_at FROM notifications;
    CREATE TABLE notification_preferences (
        user_id uuid PRIMARY KEY REFERENCES users(id), version integer NOT NULL CHECK(version > 0),
        enabled jsonb NOT NULL, updated_at timestamptz NOT NULL
    );
    """)


def downgrade():
    op.execute("""
    DROP TABLE notification_preferences, notification_events;
    ALTER TABLE notifications DROP COLUMN category, DROP COLUMN source_event_id;
    """)
