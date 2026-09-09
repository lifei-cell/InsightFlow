CREATE TABLE agent.analysis_favorites (
    analysis_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    note TEXT CHECK (note IS NULL OR length(note) <= 500),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, user_id, analysis_id),
    CONSTRAINT fk_agent_favorite_run_owner
        FOREIGN KEY (analysis_id, tenant_id, user_id)
        REFERENCES agent.analysis_runs(analysis_id, tenant_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX idx_agent_favorites_owner_created
    ON agent.analysis_favorites(tenant_id, user_id, created_at DESC);

CREATE TABLE agent.analysis_shares (
    share_id UUID PRIMARY KEY,
    analysis_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    token_hash CHAR(64) NOT NULL UNIQUE,
    snapshot_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CONSTRAINT ck_agent_share_snapshot_object CHECK (jsonb_typeof(snapshot_json) = 'object'),
    CONSTRAINT ck_agent_share_expiry CHECK (expires_at > created_at),
    CONSTRAINT fk_agent_share_run_owner
        FOREIGN KEY (analysis_id, tenant_id, user_id)
        REFERENCES agent.analysis_runs(analysis_id, tenant_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX idx_agent_shares_owner_created
    ON agent.analysis_shares(tenant_id, user_id, created_at DESC);
CREATE INDEX idx_agent_shares_expiry ON agent.analysis_shares(expires_at);

CREATE TABLE agent.anomaly_subscriptions (
    subscription_id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    metric_id TEXT NOT NULL CHECK (metric_id ~ '^[a-z][a-z0-9_]*$'),
    direction TEXT NOT NULL CHECK (direction IN ('increase', 'decrease', 'absolute')),
    threshold_percent DOUBLE PRECISION NOT NULL
        CHECK (threshold_percent >= 0 AND threshold_percent <= 1000),
    interval_hours INTEGER NOT NULL CHECK (interval_hours BETWEEN 1 AND 720),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    next_check_at TIMESTAMPTZ NOT NULL,
    last_checked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_agent_subscription_owner UNIQUE (subscription_id, tenant_id, user_id)
);

CREATE INDEX idx_agent_subscriptions_owner_created
    ON agent.anomaly_subscriptions(tenant_id, user_id, created_at DESC);
CREATE INDEX idx_agent_subscriptions_due
    ON agent.anomaly_subscriptions(next_check_at) WHERE active = TRUE;

CREATE TABLE agent.anomaly_checks (
    event_id UUID PRIMARY KEY,
    subscription_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    result_json JSONB NOT NULL,
    triggered BOOLEAN NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_agent_anomaly_result_object CHECK (jsonb_typeof(result_json) = 'object'),
    CONSTRAINT fk_agent_anomaly_subscription_owner
        FOREIGN KEY (subscription_id, tenant_id, user_id)
        REFERENCES agent.anomaly_subscriptions(subscription_id, tenant_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX idx_agent_anomaly_checks_owner_created
    ON agent.anomaly_checks(tenant_id, user_id, checked_at DESC);
