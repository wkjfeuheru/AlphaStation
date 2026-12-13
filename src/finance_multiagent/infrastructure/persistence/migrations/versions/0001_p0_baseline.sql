CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE users (
    id            uuid        PRIMARY KEY,
    email         text        NOT NULL,
    display_name  text        NOT NULL,
    password_hash text        NOT NULL,
    role          text        NOT NULL DEFAULT 'member',
    status        text        NOT NULL DEFAULT 'active',
    last_login_at timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_users_email   UNIQUE (email),
    CONSTRAINT ck_users_role    CHECK (role IN ('member', 'approver', 'admin')),
    CONSTRAINT ck_users_status  CHECK (status IN ('active', 'disabled'))
);

CREATE TABLE sessions (
    id           uuid        PRIMARY KEY,
    user_id      uuid        NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    expires_at   timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    ip           inet,
    user_agent   text,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_sessions_user_expires ON sessions (user_id, expires_at);

CREATE TABLE workspaces (
    id               uuid        PRIMARY KEY,
    name             text        NOT NULL,
    goal             text,
    tickers          text[]      NOT NULL DEFAULT '{}',
    turn_warn_cny    numeric(18,6) NOT NULL DEFAULT 5,
    turn_limit_cny   numeric(18,6) NOT NULL DEFAULT 20,
    CONSTRAINT ck_workspaces_budget CHECK (turn_warn_cny >= 0 AND turn_limit_cny > 0 AND turn_warn_cny <= turn_limit_cny),
    root_path        text,
    owner_id         uuid        NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    status           text        NOT NULL DEFAULT 'active',
    pinned           boolean     NOT NULL DEFAULT false,
    last_activity_at timestamptz NOT NULL DEFAULT now(),
    archived_at      timestamptz,
    version          integer     NOT NULL DEFAULT 1,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_workspaces_status CHECK (status IN ('active', 'archived'))
);
CREATE INDEX idx_workspaces_status_activity ON workspaces (status, last_activity_at DESC);
CREATE INDEX idx_workspaces_owner ON workspaces (owner_id);
CREATE INDEX idx_workspaces_name_trgm ON workspaces USING gin (name gin_trgm_ops);

CREATE TABLE threads (
    id             uuid        PRIMARY KEY,
    workspace_id   uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    title          text,
    status         text        NOT NULL DEFAULT 'active',
    created_by     text        NOT NULL,
    last_turn_at   timestamptz,
    metadata       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    version        integer     NOT NULL DEFAULT 1,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_threads_status CHECK (status IN ('active', 'archived'))
);
CREATE INDEX idx_threads_ws_turn ON threads (workspace_id, last_turn_at DESC);
CREATE INDEX idx_threads_title_trgm ON threads USING gin (title gin_trgm_ops);

CREATE TABLE turns (
    id                   uuid        PRIMARY KEY,
    workspace_id         uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    thread_id            uuid        NOT NULL REFERENCES threads (id) ON DELETE RESTRICT,
    seq                  integer     NOT NULL,
    status               text        NOT NULL DEFAULT 'queued',
    input_json           jsonb       NOT NULL,
    requested_skill_refs jsonb,
    skill_binding        jsonb,
    idempotency_key      text,
    answer_json          jsonb,
    checkpoint_id        text,
    usage_json           jsonb,
    error                text,
    heartbeat_at         timestamptz,
    started_at           timestamptz,
    ended_at             timestamptz,
    created_at           timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_turns_thread_seq UNIQUE (thread_id, seq),
    CONSTRAINT ck_turns_status CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled'))
);
CREATE UNIQUE INDEX uq_turns_idem ON turns (thread_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE UNIQUE INDEX uq_turns_active ON turns (thread_id) WHERE status IN ('queued', 'running');
CREATE INDEX idx_turns_status_heartbeat ON turns (status, heartbeat_at);
CREATE INDEX idx_turns_ws_created ON turns (workspace_id, created_at DESC);

CREATE TABLE turn_events (
    id           uuid        PRIMARY KEY,
    workspace_id uuid        NOT NULL,
    thread_id    uuid        NOT NULL,
    turn_id      uuid,
    thread_seq   bigint      NOT NULL,
    type         text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_turn_events_thread_seq UNIQUE (thread_id, thread_seq)
);
CREATE INDEX idx_turn_events_turn ON turn_events (turn_id);
CREATE INDEX idx_turn_events_ws_created ON turn_events (workspace_id, created_at DESC);

CREATE TABLE plans (
    id                     uuid        PRIMARY KEY,
    workspace_id           uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    origin_thread_id       uuid        REFERENCES threads (id) ON DELETE RESTRICT,
    source                 text        NOT NULL,
    mode_rationale         text        NOT NULL,
    status                 text        NOT NULL DEFAULT 'draft',
    waiting_reason         text,
    pause_requested        boolean     NOT NULL DEFAULT false,
    title                  text,
    posture                text        NOT NULL DEFAULT 'unknown',
    posture_reason         text,
    inputs                 jsonb       NOT NULL DEFAULT '{}'::jsonb,
    input_schema           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    template_name          text,
    template_snapshot      jsonb,
    template_snapshot_hash text,
    template_bundle_ref    jsonb,
    requested_skill_refs   jsonb,
    activated_optional_task_keys jsonb NOT NULL DEFAULT '[]'::jsonb,
    completion_policy      jsonb       NOT NULL,
    completion_verdict     jsonb,
    evaluator_task_id      uuid,
    plan_version           integer     NOT NULL DEFAULT 1,
    budget                 jsonb,
    created_by             text        NOT NULL,
    started_at             timestamptz,
    ended_at               timestamptz,
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_plans_source  CHECK (source IN ('workflow', 'direct', 'delegated')),
    CONSTRAINT ck_plans_status  CHECK (status IN ('draft', 'planned', 'running', 'waiting', 'succeeded', 'failed', 'cancelled')),
    CONSTRAINT ck_plans_waiting CHECK ((status = 'waiting') = (waiting_reason IS NOT NULL) AND (waiting_reason IS NULL OR waiting_reason IN ('approval', 'needs_attention', 'completion_unsatisfied', 'paused'))),
    CONSTRAINT ck_plans_posture CHECK (posture IN ('review-ready', 'screen-grade', 'blocked', 'unknown')),
    CONSTRAINT ck_plans_source_template CHECK (
        (source = 'workflow' AND template_name IS NOT NULL)
        OR (source IN ('direct', 'delegated') AND template_name IS NULL)
    )
);
CREATE INDEX idx_plans_ws_created ON plans (workspace_id, created_at DESC);
CREATE INDEX idx_plans_source ON plans (source, created_at DESC);
CREATE INDEX idx_plans_status_updated ON plans (status, updated_at DESC);
CREATE INDEX idx_plans_origin_thread ON plans (origin_thread_id);
CREATE INDEX idx_plans_ticker ON plans ((inputs ->> 'ticker'));
CREATE INDEX idx_plans_title_trgm ON plans USING gin (title gin_trgm_ops);

CREATE TABLE tasks (
    id                     uuid        PRIMARY KEY,
    workspace_id           uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    plan_id                uuid        NOT NULL REFERENCES plans (id) ON DELETE RESTRICT,
    task_key               text        NOT NULL,
    kind                   text        NOT NULL,
    profile                text,
    brief                  jsonb       NOT NULL DEFAULT '{}'::jsonb,
    tool_grant             jsonb,
    skill_binding          jsonb,
    workflow_tool_versions jsonb,
    input_bindings         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    outputs_spec           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    status                 text        NOT NULL DEFAULT 'PENDING',
    waiting_reason         text,
    current_task_run_id    uuid,
    attempts               integer     NOT NULL DEFAULT 0,
    max_attempts           integer     NOT NULL DEFAULT 3,
    revision_count         integer     NOT NULL DEFAULT 0,
    last_error             text,
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now(),
    started_at             timestamptz,
    ended_at               timestamptz,
    CONSTRAINT uq_tasks_plan_key UNIQUE (plan_id, task_key),
    CONSTRAINT ck_tasks_profile CHECK ((kind = 'agent') = (profile IS NOT NULL) AND (profile IS NULL OR profile IN ('leader','data-research','domain-research','financial-analysis','review'))),
    CONSTRAINT ck_tasks_kind    CHECK (kind IN ('agent', 'tool', 'job', 'gate', 'approval')),
    CONSTRAINT ck_tasks_status  CHECK (status IN ('PENDING', 'READY', 'RUNNING', 'RETRYING', 'WAITING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    CONSTRAINT ck_tasks_waiting CHECK (waiting_reason IS NULL OR waiting_reason IN ('approval', 'needs_attention'))
);
CREATE INDEX idx_tasks_plan_status ON tasks (plan_id, status);
CREATE INDEX idx_tasks_status_updated ON tasks (status, updated_at);

CREATE TABLE task_dependencies (
    plan_id      uuid NOT NULL REFERENCES plans (id) ON DELETE RESTRICT,
    from_task_id uuid NOT NULL REFERENCES tasks (id) ON DELETE RESTRICT,
    to_task_id   uuid NOT NULL REFERENCES tasks (id) ON DELETE RESTRICT,
    CONSTRAINT pk_task_dependencies PRIMARY KEY (plan_id, from_task_id, to_task_id),
    CONSTRAINT ck_task_deps_no_self CHECK (from_task_id <> to_task_id)
);
CREATE INDEX idx_task_deps_to ON task_dependencies (to_task_id);
CREATE INDEX idx_task_deps_from ON task_dependencies (from_task_id);

CREATE TABLE task_runs (
    id                     uuid        PRIMARY KEY,
    workspace_id           uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    task_id                uuid        NOT NULL REFERENCES tasks (id) ON DELETE RESTRICT,
    attempt                integer     NOT NULL,
    status                 text        NOT NULL DEFAULT 'running',
    resolved_inputs        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    input_fingerprint      text        NOT NULL,
    skill_binding          jsonb,
    workflow_skill_binding jsonb,
    workflow_tool_versions jsonb,
    tool_surface_hash      text,
    output_ports           jsonb,
    checkpoint_id          text,
    usage_json             jsonb,
    error                  text,
    superseded_by          uuid,
    superseded_at          timestamptz,
    started_at             timestamptz,
    ended_at               timestamptz,
    created_at             timestamptz NOT NULL DEFAULT now(),
    lease_expires_at       timestamptz,
    CONSTRAINT uq_task_runs_attempt UNIQUE (task_id, attempt),
    CONSTRAINT ck_task_runs_status CHECK (status IN ('running', 'succeeded', 'failed', 'waiting', 'cancelled'))
);
CREATE INDEX idx_task_runs_lease ON task_runs (lease_expires_at) WHERE status = 'running';
CREATE INDEX idx_task_runs_fingerprint ON task_runs (input_fingerprint);

CREATE TABLE plan_events (
    id           uuid        PRIMARY KEY,
    workspace_id uuid        NOT NULL,
    plan_id      uuid        NOT NULL,
    seq          bigint      NOT NULL,
    thread_id    uuid,
    thread_seq   bigint,
    type         text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_plan_events_plan_seq UNIQUE (plan_id, seq)
);
CREATE INDEX idx_plan_events_ws_created ON plan_events (workspace_id, created_at DESC);
CREATE UNIQUE INDEX uq_plan_events_thread_seq ON plan_events (thread_id, thread_seq)
    WHERE thread_seq IS NOT NULL;

CREATE TABLE artifacts (
    id             uuid        PRIMARY KEY,
    workspace_id   uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    thread_id      uuid        REFERENCES threads (id) ON DELETE RESTRICT,
    plan_id        uuid        REFERENCES plans (id) ON DELETE RESTRICT,
    task_id        uuid        REFERENCES tasks (id) ON DELETE RESTRICT,
    task_run_id    uuid        REFERENCES task_runs (id) ON DELETE RESTRICT,
    kind           text        NOT NULL,
    logical_id     text        NOT NULL,
    version        integer     NOT NULL,
    is_current     boolean     NOT NULL DEFAULT true,
    schema_version text,
    storage_uri    text        NOT NULL,
    mime           text,
    size_bytes     bigint,
    sha256         char(64),
    created_by     text        NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_artifacts_logical_version UNIQUE (logical_id, version),
    CONSTRAINT ck_artifacts_report_hash CHECK (kind NOT IN ('draft','report_json','final_md','final_docx','final_pdf') OR (sha256 IS NOT NULL AND sha256 ~ '^[0-9a-f]{64}$')),
    CONSTRAINT ck_artifacts_kind CHECK (kind IN ('facts', 'evidence', 'analysis', 'report_json', 'draft', 'chart', 'final_md', 'final_docx', 'final_pdf', 'file'))
);
CREATE UNIQUE INDEX uq_artifacts_current ON artifacts (logical_id) WHERE is_current;
CREATE INDEX idx_artifacts_plan_kind ON artifacts (plan_id, kind);
CREATE INDEX idx_artifacts_ws_created ON artifacts (workspace_id, created_at DESC);
CREATE INDEX idx_artifacts_sha256 ON artifacts (sha256);
CREATE INDEX idx_artifacts_task_run ON artifacts (task_run_id);

CREATE TABLE approvals (
    id               uuid        PRIMARY KEY,
    workspace_id     uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    plan_id          uuid        NOT NULL REFERENCES plans (id) ON DELETE RESTRICT,
    task_id          uuid        NOT NULL REFERENCES tasks (id) ON DELETE RESTRICT,
    task_run_id      uuid        NOT NULL REFERENCES task_runs (id) ON DELETE RESTRICT,
    artifact_id      uuid        NOT NULL REFERENCES artifacts (id) ON DELETE RESTRICT,
    artifact_version integer     NOT NULL,
    superseded_by    uuid,
    status           text        NOT NULL DEFAULT 'pending',
    question         text,
    summary          text,
    risk             text,
    gate_summary     jsonb,
    assignee_id      uuid        REFERENCES users (id) ON DELETE RESTRICT,
    due_at           timestamptz,
    decided_by       uuid        REFERENCES users (id) ON DELETE RESTRICT,
    decision         text,
    comment          text,
    decided_at       timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_approvals_decided CHECK (status NOT IN ('approved','rejected') OR
        (decided_at IS NOT NULL AND decided_by IS NOT NULL AND comment IS NOT NULL AND btrim(comment) <> ''
         AND decision IS NOT NULL AND ((status = 'approved' AND decision = 'approve') OR (status = 'rejected' AND decision = 'reject')))),
    CONSTRAINT ck_approvals_status   CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'cancelled')),
    CONSTRAINT ck_approvals_decision CHECK (decision IS NULL OR decision IN ('approve', 'reject'))
);
CREATE INDEX idx_approvals_status_due ON approvals (status, due_at);
CREATE INDEX idx_approvals_assignee ON approvals (assignee_id, status);
CREATE INDEX idx_approvals_plan_status ON approvals (plan_id, status);
CREATE UNIQUE INDEX uq_approvals_active_artifact ON approvals (artifact_id, artifact_version)
    WHERE status = 'pending';

CREATE TABLE api_idempotency (
    id              uuid PRIMARY KEY,
    actor_id        text NOT NULL,
    path            text NOT NULL,
    key             text NOT NULL,
    request_hash    char(64) NOT NULL,
    response_status integer NOT NULL,
    response_json   jsonb,
    expires_at      timestamptz NOT NULL,
    CONSTRAINT uq_api_idempotency_request UNIQUE (actor_id, path, key)
);
CREATE INDEX idx_api_idempotency_expiry ON api_idempotency (expires_at);

CREATE TABLE outbox (
    id           uuid        PRIMARY KEY,
    topic        text        NOT NULL,
    payload      jsonb       NOT NULL,
    status       text        NOT NULL DEFAULT 'pending',
    attempts     integer     NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    created_at   timestamptz NOT NULL DEFAULT now(),
    sent_at      timestamptz,
    CONSTRAINT ck_outbox_status CHECK (status IN ('pending', 'sent', 'failed'))
);
CREATE INDEX idx_outbox_status_available ON outbox (status, available_at);

CREATE TABLE provenance_records (
    id              uuid        PRIMARY KEY,
    workspace_id    uuid        NOT NULL,
    turn_id         uuid,
    plan_id         uuid,
    task_run_id     uuid,
    agent           text        NOT NULL,
    source          text        NOT NULL,
    tool            text,
    endpoint        text,
    params_hash     text,
    params_redacted jsonb,
    as_of           timestamptz,
    fetched_at      timestamptz,
    result_hash     text,
    raw_result      jsonb,
    result_artifact_ref jsonb,
    CONSTRAINT ck_prov_result_storage CHECK (raw_result IS NULL OR result_artifact_ref IS NULL),
    snippet         text,
    uri             text,
    locator         text,
    status          text        NOT NULL DEFAULT 'ok',
    freshness       text,
    pit_quality     text,
    request_id      text,
    cache_hit       boolean     NOT NULL DEFAULT false,
    confidence      text,
    warnings        jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_prov_status     CHECK (status IN ('ok', 'error')),
    CONSTRAINT ck_prov_freshness  CHECK (freshness IS NULL OR freshness IN ('realtime', 'eod', 'delayed', 'stale', 'unknown')),
    CONSTRAINT ck_prov_pit        CHECK (pit_quality IS NULL OR pit_quality IN ('strict', 'reconstructed', 'snapshot_only', 'not_applicable')),
    CONSTRAINT ck_prov_confidence CHECK (confidence IS NULL OR confidence IN ('high', 'medium', 'low'))
);
CREATE INDEX idx_prov_ws_created ON provenance_records (workspace_id, created_at DESC);
CREATE INDEX idx_prov_turn ON provenance_records (turn_id);
CREATE INDEX idx_prov_plan_taskrun ON provenance_records (plan_id, task_run_id);
CREATE INDEX idx_prov_source_created ON provenance_records (source, created_at DESC);
CREATE UNIQUE INDEX uq_prov_ws_request ON provenance_records (workspace_id, request_id) WHERE request_id IS NOT NULL;
CREATE INDEX idx_prov_result_hash ON provenance_records (result_hash);

CREATE TABLE files (
    id           uuid        PRIMARY KEY,
    workspace_id uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    path         text        NOT NULL,
    name         text        NOT NULL,
    mime         text,
    size_bytes   bigint,
    sha256       char(64),
    origin       text        NOT NULL DEFAULT 'upload',
    readonly     boolean     NOT NULL DEFAULT false,
    preview_text text,
    storage_uri  text        NOT NULL,
    uploaded_by  text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    removed_at   timestamptz,
    CONSTRAINT ck_files_origin CHECK (origin IN ('upload', 'agent', 'tool'))
);
CREATE UNIQUE INDEX uq_files_ws_path ON files (workspace_id, path) WHERE removed_at IS NULL;
CREATE INDEX idx_files_sha256 ON files (sha256);
CREATE INDEX idx_files_name_trgm ON files USING gin (name gin_trgm_ops);

CREATE TABLE jobs (
    id               uuid        PRIMARY KEY,
    workspace_id     uuid        NOT NULL REFERENCES workspaces (id) ON DELETE RESTRICT,
    kind             text        NOT NULL,
    status           text        NOT NULL DEFAULT 'queued',
    input_json       jsonb       NOT NULL,
    input_hash       text        NOT NULL,
    idempotency_key  text        NOT NULL,
    attempts         integer     NOT NULL DEFAULT 0,
    max_attempts     integer     NOT NULL DEFAULT 3,
    heartbeat_at     timestamptz,
    lease_expires_at timestamptz,
    log_uri          text,
    artifact_uri     text,
    error            text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    started_at       timestamptz,
    ended_at         timestamptz,
    CONSTRAINT uq_jobs_kind_idem UNIQUE (workspace_id, kind, idempotency_key),
    CONSTRAINT ck_jobs_kind   CHECK (kind IN ('etl', 'factor', 'backtest')),
    CONSTRAINT ck_jobs_status CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled'))
);
CREATE INDEX idx_jobs_status_kind_created ON jobs (status, kind, created_at);
CREATE INDEX idx_jobs_lease ON jobs (lease_expires_at);

CREATE TABLE model_configs (
    id              uuid         PRIMARY KEY,
    tier            text         NOT NULL,
    model_name      text         NOT NULL,
    provider        text         NOT NULL,
    status          text         NOT NULL DEFAULT 'online',
    max_concurrency integer      NOT NULL DEFAULT 4,
    price_per_mtok  numeric(12,4),
    latency_ms      integer,
    is_default      boolean      NOT NULL DEFAULT false,
    updated_at      timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT ck_model_configs_tier   CHECK (tier IN ('fast', 'standard', 'strong')),
    CONSTRAINT ck_model_configs_status CHECK (status IN ('online', 'offline'))
);
CREATE UNIQUE INDEX uq_model_configs_default ON model_configs (tier) WHERE is_default;

CREATE TABLE connectors (
    id               uuid        PRIMARY KEY,
    name             text        NOT NULL,
    display_name     text        NOT NULL,
    kind             text        NOT NULL,
    transport        text        NOT NULL,
    endpoint         text        NOT NULL,
    auth_ref         text,
    headers_json     jsonb       NOT NULL DEFAULT '{}'::jsonb,
    is_builtin       boolean     NOT NULL DEFAULT false,
    enabled          boolean     NOT NULL DEFAULT true,
    status           text        NOT NULL DEFAULT 'ok',
    capabilities     jsonb       NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(capabilities) = 'array'),
    discovered_tools jsonb       NOT NULL DEFAULT '[]'::jsonb,
    enabled_tools    jsonb       NOT NULL DEFAULT '[]'::jsonb,
    last_error       text,
    latency_ms       integer,
    last_checked_at  timestamptz,
    created_by       text        NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_connectors_name UNIQUE (name),
    CONSTRAINT ck_connectors_kind      CHECK (kind IN ('mcp', 'http')),
    CONSTRAINT ck_connectors_transport CHECK (transport IN ('streamable_http', 'sse')),
    CONSTRAINT ck_connectors_status    CHECK (status IN ('ok', 'degraded', 'down'))
);
CREATE INDEX idx_connectors_status_enabled ON connectors (status, enabled);

CREATE TABLE skill_bundles (
    id            uuid        PRIMARY KEY,
    name          text        NOT NULL,
    kind          text        NOT NULL,
    version       text        NOT NULL,
    fingerprint   text        NOT NULL,
    manifest_hash text        NOT NULL,
    bundle_uri    text        NOT NULL,
    manifest      jsonb       NOT NULL,
    status        text        NOT NULL DEFAULT 'current',
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_skill_bundles_name_fp UNIQUE (name, fingerprint),
    CONSTRAINT ck_skill_bundles_status CHECK (status IN ('current', 'archived')),
    CONSTRAINT ck_skill_bundles_kind CHECK (kind IN ('composite', 'delivery', 'review'))
);
CREATE INDEX idx_skill_bundles_name_created ON skill_bundles (name, created_at DESC);
CREATE INDEX idx_skill_bundles_fingerprint ON skill_bundles (fingerprint);

CREATE TABLE skill_registry (
    id                uuid        PRIMARY KEY,
    name              text        NOT NULL,
    kind              text        NOT NULL,
    current_bundle_id uuid        REFERENCES skill_bundles (id) ON DELETE RESTRICT,
    status            text        NOT NULL DEFAULT 'enabled',
    source            text        NOT NULL DEFAULT 'builtin',
    adapter           text        NOT NULL DEFAULT 'native',
    stage             text        NOT NULL DEFAULT 'P0',
    user_selectable   boolean     NOT NULL DEFAULT false,
    allowed_profiles  jsonb       NOT NULL DEFAULT '[]'::jsonb,
    required_capabilities jsonb   NOT NULL DEFAULT '[]'::jsonb,
    "references"      jsonb       NOT NULL DEFAULT '[]'::jsonb,
    description       text,
    workflow_name     text,
    discovered_at     timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_skill_registry_name UNIQUE (name),
    CONSTRAINT ck_skill_registry_status CHECK (status IN ('enabled', 'disabled')),
    CONSTRAINT ck_skill_registry_kind CHECK (kind IN ('composite', 'delivery', 'review')),
    CONSTRAINT ck_skill_registry_adapter CHECK (adapter IN ('native', 'legacy')),
    CONSTRAINT ck_skill_registry_stage CHECK (stage IN ('P0', 'P1'))
);

CREATE TABLE workflow_templates (
    id                uuid        PRIMARY KEY,
    skill_name        text        NOT NULL,
    skill_fingerprint text        NOT NULL,
    bundle_uri        text        NOT NULL,
    template_path     text        NOT NULL,
    template_hash     text        NOT NULL,
    parsed            jsonb       NOT NULL,
    status            text        NOT NULL DEFAULT 'active',
    synced_at         timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_workflow_templates UNIQUE (skill_name, skill_fingerprint),
    CONSTRAINT ck_workflow_templates_status CHECK (status IN ('active', 'invalid'))
);

CREATE TABLE notifications (
    id         uuid        PRIMARY KEY,
    user_id    uuid        NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    user_seq   bigint      NOT NULL,
    CONSTRAINT uq_notifications_user_seq UNIQUE (user_id, user_seq),
    tone       text        NOT NULL DEFAULT 'info',
    icon       text,
    title      text        NOT NULL,
    body       text,
    href       text,
    read_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_notifications_tone CHECK (tone IN ('ok', 'warn', 'info'))
);
CREATE INDEX idx_notifications_user_read ON notifications (user_id, read_at, created_at DESC);

CREATE TABLE cost_ledger (
    id                uuid          PRIMARY KEY,
    workspace_id      uuid          NOT NULL,
    turn_id           uuid,
    plan_id           uuid,
    task_run_id       uuid,
    job_id            uuid,
    agent             text          NOT NULL,
    duration_ms       bigint,
    model_tier        text,
    model_name        text,
    prompt_tokens     integer       NOT NULL DEFAULT 0,
    completion_tokens integer       NOT NULL DEFAULT 0,
    cost_cny          numeric(18,6) NOT NULL DEFAULT 0,
    created_at        timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT ck_cost_ledger_tier CHECK (model_tier IS NULL OR model_tier IN ('fast', 'standard', 'strong'))
);
CREATE INDEX idx_cost_ledger_ws_created ON cost_ledger (workspace_id, created_at DESC);
CREATE INDEX idx_cost_ledger_plan ON cost_ledger (plan_id);
CREATE INDEX idx_cost_ledger_turn ON cost_ledger (turn_id);

CREATE TABLE audit_logs (
    id           uuid        PRIMARY KEY,
    workspace_id uuid,
    actor_id     text        NOT NULL,
    actor_role   text,
    action       text        NOT NULL,
    target_type  text,
    target_id    uuid,
    detail       jsonb,
    ip           inet,
    request_id   text,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_audit_actor_created ON audit_logs (actor_id, created_at DESC);
CREATE INDEX idx_audit_target ON audit_logs (target_type, target_id);
CREATE INDEX idx_audit_action_created ON audit_logs (action, created_at DESC);
CREATE INDEX idx_audit_ws_created ON audit_logs (workspace_id, created_at DESC);

COMMENT ON TABLE plans IS '一次完整研究任务的持久化执行单元；source 记录主 Agent 选定的执行模式，不是 Plan 引擎类型';
COMMENT ON COLUMN plans.source IS '执行模式：direct / delegated / workflow；创建后不可更新';
COMMENT ON COLUMN plans.mode_rationale IS '主 Agent 选择该执行模式的简短理由';
COMMENT ON COLUMN plans.activated_optional_task_keys IS 'Workflow 已激活的 optional_tasks；须 ⊆ 模板声明';
COMMENT ON COLUMN plans.completion_policy IS 'PlanCompletionPolicy：all_tasks / acceptance；delegated 强制 acceptance';
COMMENT ON COLUMN plans.posture IS '结论就绪度：review-ready / screen-grade / blocked / unknown';
COMMENT ON TABLE tasks IS 'Plan 内最小可调度节点；status 为执行尝试的汇总';
COMMENT ON COLUMN tasks.tool_grant IS 'Task 动态授权：capabilities ⊆ profile 白名单，deny 再减；空则 default_grant';
COMMENT ON COLUMN tasks.skill_binding IS '声明态技能：name/pinned_references/reference_budget；agent 至多一 Bundle；非 agent 可空';
COMMENT ON COLUMN task_runs.skill_binding IS '运行态：实际加载的 SKILL.md 与 references 路径及内容指纹';
COMMENT ON TABLE skill_registry IS 'Skill Registry：Bundle 为注册单位；references 仅为目录卡';
COMMENT ON COLUMN skill_registry.kind IS 'composite / delivery / review；原子方法不单独注册';
COMMENT ON COLUMN skill_registry.required_capabilities IS 'Bundle 所需 capability 组，如 data.market；不绑定 MCP 工具名';
COMMENT ON COLUMN connectors.discovered_tools IS 'tools/list 原样快照 + 运营打的 capability / alias';
COMMENT ON COLUMN connectors.enabled_tools IS '暴露给模型的 MCP 原名；qualified_name = name::original';
COMMENT ON COLUMN skill_registry.user_selectable IS '是否出现在聊天技能选择器；与发现接口可见性独立';
COMMENT ON TABLE task_runs IS '每次实际执行的不可变记录；是执行尝试的真相';
COMMENT ON COLUMN tasks.current_task_run_id IS '当前有效执行指针；下游解析与完成判定只读此值';
COMMENT ON TABLE task_dependencies IS '仅表达执行顺序，不传递数据';
COMMENT ON COLUMN artifacts.logical_id IS '同一产物系列的全局键，含来源 Plan 或 Thread UUID 与输出端口，同标的不同 Plan 各自版本化';
COMMENT ON COLUMN artifacts.sha256 IS '内容指纹；冻结报告必填；QC/Review/Approval/Render 必须一致';
COMMENT ON COLUMN approvals.artifact_version IS '与 artifact_id 共同锁定被审批的草稿版本；指纹读 artifacts.sha256';
COMMENT ON COLUMN approvals.gate_summary IS 'qc 三检查摘要，来自 GateService，不经 LLM';
COMMENT ON COLUMN task_runs.output_ports IS '命名输出；qc_verdict / review verdict 绑定同一报告 sha256';
COMMENT ON TABLE provenance_records IS '数据与文档访问溯源；同步写入、fail-closed、保留 2 年';
COMMENT ON TABLE outbox IS '事务性发件箱，保证提交后必达的副作用';
COMMENT ON TABLE skill_bundles IS '技能包不可变快照；write-once，历史不删除';
