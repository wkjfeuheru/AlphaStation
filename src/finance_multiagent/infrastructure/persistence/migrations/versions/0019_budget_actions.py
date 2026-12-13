"""Allow owner decisions before a delivery exists."""
from alembic import op

revision = "0019_budget_actions"
down_revision = "0018_storage_recovery"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE workspaces ADD COLUMN budget_caps jsonb NOT NULL DEFAULT '{}';
        ALTER TABLE pending_actions ALTER COLUMN delivery_id DROP NOT NULL,
          ADD COLUMN plan_id uuid REFERENCES plans(id) ON DELETE CASCADE,
          DROP CONSTRAINT pending_actions_kind_check,
          ADD CONSTRAINT pending_action_scope CHECK (
            (kind='extend_budget' AND delivery_id IS NULL AND plan_id IS NOT NULL)
            OR (kind IN ('confirm_delivery','resolve_blocker','clarify_purpose')
                AND delivery_id IS NOT NULL AND plan_id IS NULL));
        CREATE UNIQUE INDEX uq_pending_budget ON pending_actions(plan_id)
            WHERE kind='extend_budget' AND status='pending';

        INSERT INTO pending_actions(id,plan_id,user_id,kind,status,version,detail,created_at)
        SELECT gen_random_uuid(),p.id,u.id,'extend_budget','pending',1,
          jsonb_build_object('available_actions',jsonb_build_array('extend_budget'),
            'continuation_scope',p.title,'requested_increase','{}'::jsonb,
            'resume_wait_seq',CASE WHEN p.execution_status='WAITING' AND (
                w.reason IN ('quota_exceeded','budget_exceeded') OR (w.reason='quality_blocked' AND legacy.id IS NOT NULL) OR
                (w.reason='needs_attention' AND pr.error ~ '^(tokens|cost_cny|tool_calls|execution_ms|recoveries) 预算不足$|^研究执行时长预算已耗尽$'))
                THEN w.seq END, 'previous_blocker',legacy.id), now()
        FROM plans p JOIN users u ON u.id::text=p.root_spec->>'initiator_id'
        LEFT JOIN plan_runs pr ON pr.id=p.current_plan_run_id
        LEFT JOIN LATERAL (SELECT seq,payload->>'reason' AS reason FROM plan_events e
            WHERE e.plan_id=p.id AND e.type='plan.waiting' ORDER BY seq DESC LIMIT 1) w ON true
        LEFT JOIN LATERAL (SELECT a.id FROM pending_actions a
            JOIN delivery_records d ON d.id=a.delivery_id JOIN result_versions r ON r.id=d.result_version_id
            WHERE r.plan_id=p.id AND a.status='pending' AND a.kind='resolve_blocker'
              AND a.detail->>'reason'='budget_limit' AND r.id::text=p.orchestration->'delivery'->>'candidate'
            ORDER BY a.created_at DESC LIMIT 1) legacy ON true
        WHERE p.runtime_version=2 AND p.orchestration IS NOT NULL AND p.execution_status IN ('PENDING','RUNNING','WAITING','RECOVERING')
          AND ((p.execution_status='WAITING' AND (w.reason IN ('quota_exceeded','budget_exceeded') OR
              (w.reason='quality_blocked' AND legacy.id IS NOT NULL) OR
              (w.reason='needs_attention' AND pr.error ~ '^(tokens|cost_cny|tool_calls|execution_ms|recoveries) 预算不足$|^研究执行时长预算已耗尽$')))
            OR EXISTS (SELECT FROM tasks t WHERE t.plan_id=p.id AND t.status='WAITING'
                       AND t.waiting_reason IN ('quota_exceeded','budget_exceeded')));
    """)


def downgrade():
    # Existing research decisions and administrator caps require an explicit archival migration.
    op.execute("""
        DO $$ BEGIN IF EXISTS (SELECT FROM workspaces WHERE budget_caps <> '{}')
           OR EXISTS (SELECT FROM pending_actions WHERE plan_id IS NOT NULL) THEN
           RAISE EXCEPTION 'Archive budget decisions and workspace caps before downgrade';
        END IF; END $$;
        DROP INDEX uq_pending_budget;
        ALTER TABLE pending_actions DROP CONSTRAINT pending_action_scope, DROP COLUMN plan_id,
          ALTER COLUMN delivery_id SET NOT NULL, ADD CONSTRAINT pending_actions_kind_check
          CHECK(kind IN ('confirm_delivery','resolve_blocker','clarify_purpose'));
        ALTER TABLE workspaces DROP COLUMN budget_caps;
    """)
