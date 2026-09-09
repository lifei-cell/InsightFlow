CREATE TABLE agent.analysis_jobs (
    job_id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    request_json JSONB NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'queued', 'running', 'cancel_requested', 'completed',
            'failed', 'cancelled', 'timed_out'
        )
    ),
    budget_json JSONB NOT NULL,
    steps_json JSONB NOT NULL DEFAULT '[]'::JSONB,
    attempt SMALLINT NOT NULL DEFAULT 1 CHECK (attempt BETWEEN 1 AND 100),
    retry_of_job_id UUID,
    analysis_id UUID,
    cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
    error_code TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_agent_analysis_jobs_owner UNIQUE (job_id, tenant_id, user_id),
    CONSTRAINT ck_agent_analysis_jobs_request_object
        CHECK (jsonb_typeof(request_json) = 'object'),
    CONSTRAINT ck_agent_analysis_jobs_budget_object
        CHECK (jsonb_typeof(budget_json) = 'object'),
    CONSTRAINT ck_agent_analysis_jobs_steps_array
        CHECK (jsonb_typeof(steps_json) = 'array'),
    CONSTRAINT ck_agent_analysis_jobs_error_code
        CHECK (error_code IS NULL OR length(error_code) <= 100),
    CONSTRAINT ck_agent_analysis_jobs_error_message
        CHECK (error_message IS NULL OR length(error_message) <= 500)
);

CREATE INDEX idx_agent_analysis_jobs_owner_created
    ON agent.analysis_jobs(tenant_id, user_id, created_at DESC);

CREATE INDEX idx_agent_analysis_jobs_status_updated
    ON agent.analysis_jobs(status, updated_at);

CREATE INDEX idx_agent_analysis_jobs_expiry
    ON agent.analysis_jobs(expires_at);
