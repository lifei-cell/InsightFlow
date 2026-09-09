ALTER TABLE agent.analysis_jobs
    ADD COLUMN available_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ADD COLUMN lease_owner TEXT,
    ADD COLUMN lease_token UUID,
    ADD COLUMN lease_expires_at TIMESTAMPTZ,
    ADD COLUMN heartbeat_at TIMESTAMPTZ,
    ADD COLUMN recovery_count INTEGER NOT NULL DEFAULT 0 CHECK (recovery_count >= 0);

ALTER TABLE agent.analysis_jobs
    ADD CONSTRAINT ck_agent_analysis_jobs_lease
        CHECK (
            (lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL)
            OR
            (lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        );

DROP INDEX agent.idx_agent_analysis_jobs_status_updated;

CREATE INDEX idx_agent_analysis_jobs_claim
    ON agent.analysis_jobs(status, available_at, lease_expires_at, created_at);

ALTER TABLE agent.analysis_runs
    ADD COLUMN source_job_id UUID;

CREATE UNIQUE INDEX uq_agent_analysis_runs_source_job
    ON agent.analysis_runs(source_job_id)
    WHERE source_job_id IS NOT NULL;
