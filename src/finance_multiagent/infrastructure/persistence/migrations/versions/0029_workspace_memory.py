"""Keep unscoped preferences as a private import archive."""
from alembic import op

revision = "0029_workspace_memory"
down_revision = "0028_session_memory"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE structured_memories
      ADD COLUMN workspace_id uuid REFERENCES workspaces(id),
      ADD COLUMN key text, ADD COLUMN candidate_id uuid,
      ADD CONSTRAINT preference_scope CHECK ((workspace_id IS NULL) = (key IS NULL));
    CREATE UNIQUE INDEX preference_current_key ON structured_memories(workspace_id,key)
      WHERE current AND workspace_id IS NOT NULL;
    ALTER TABLE memory_publications ADD COLUMN candidate_id uuid,
      ADD COLUMN schema_version integer NOT NULL DEFAULT 1;
    UPDATE memory_publications p SET candidate_id=c.id FROM memory_candidates c WHERE p.logical_id=c.id;
    ALTER TABLE memory_candidates
      DROP CONSTRAINT memory_candidates_workspace_id_actor_id_fingerprint_key,
      ADD COLUMN kind text NOT NULL DEFAULT 'experience' CHECK(kind IN ('preference','experience')),
      ADD COLUMN target_id uuid,
      ADD COLUMN expected_revision integer NOT NULL DEFAULT 0,
      ADD COLUMN reason text, ADD COLUMN operation text NOT NULL DEFAULT 'create',
      ADD UNIQUE(workspace_id,source_id,fingerprint);
    UPDATE memory_candidates SET target_id=id;
    CREATE INDEX candidate_memory_target ON memory_candidates(workspace_id,target_id);
    CREATE INDEX candidate_content ON memory_candidates(workspace_id,fingerprint);
    """)


def downgrade():
    raise RuntimeError("Workspace consent and version history require a verified backup")
