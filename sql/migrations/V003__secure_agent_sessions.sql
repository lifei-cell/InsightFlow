ALTER TABLE agent.sessions
    ADD COLUMN tenant_id UUID,
    ADD COLUMN user_id UUID,
    ADD COLUMN expires_at TIMESTAMPTZ;

UPDATE agent.sessions
SET tenant_id = '00000000-0000-0000-0000-000000000001',
    user_id = '00000000-0000-0000-0000-000000000001',
    expires_at = updated_at + INTERVAL '180 days';

ALTER TABLE agent.sessions
    ALTER COLUMN tenant_id SET NOT NULL,
    ALTER COLUMN user_id SET NOT NULL,
    ALTER COLUMN expires_at SET NOT NULL,
    ADD CONSTRAINT uq_agent_sessions_owner UNIQUE (session_id, tenant_id, user_id);

ALTER TABLE agent.analysis_runs
    ADD COLUMN tenant_id UUID,
    ADD COLUMN user_id UUID,
    ADD COLUMN expires_at TIMESTAMPTZ;

UPDATE agent.analysis_runs AS run
SET tenant_id = session.tenant_id,
    user_id = session.user_id,
    expires_at = run.created_at + INTERVAL '180 days'
FROM agent.sessions AS session
WHERE run.session_id = session.session_id;

ALTER TABLE agent.analysis_runs
    ALTER COLUMN tenant_id SET NOT NULL,
    ALTER COLUMN user_id SET NOT NULL,
    ALTER COLUMN expires_at SET NOT NULL,
    ADD CONSTRAINT uq_agent_runs_owner UNIQUE (analysis_id, tenant_id, user_id),
    ADD CONSTRAINT fk_agent_runs_owner
        FOREIGN KEY (session_id, tenant_id, user_id)
        REFERENCES agent.sessions(session_id, tenant_id, user_id)
        ON DELETE CASCADE;

ALTER TABLE agent.feedback
    ADD COLUMN tenant_id UUID,
    ADD COLUMN user_id UUID,
    ADD COLUMN idempotency_key TEXT,
    ADD COLUMN request_hash CHAR(64),
    ADD COLUMN expires_at TIMESTAMPTZ;

UPDATE agent.feedback AS feedback
SET tenant_id = run.tenant_id,
    user_id = run.user_id,
    idempotency_key = 'legacy:' || feedback.feedback_id::TEXT,
    request_hash = repeat('0', 64),
    expires_at = feedback.created_at + INTERVAL '180 days'
FROM agent.analysis_runs AS run
WHERE feedback.analysis_id = run.analysis_id;

ALTER TABLE agent.feedback
    ALTER COLUMN tenant_id SET NOT NULL,
    ALTER COLUMN user_id SET NOT NULL,
    ALTER COLUMN idempotency_key SET NOT NULL,
    ALTER COLUMN request_hash SET NOT NULL,
    ALTER COLUMN expires_at SET NOT NULL,
    ADD CONSTRAINT ck_agent_feedback_idempotency_key
        CHECK (length(idempotency_key) BETWEEN 8 AND 128),
    ADD CONSTRAINT uq_agent_feedback_idempotency
        UNIQUE (tenant_id, user_id, idempotency_key),
    ADD CONSTRAINT fk_agent_feedback_owner
        FOREIGN KEY (analysis_id, tenant_id, user_id)
        REFERENCES agent.analysis_runs(analysis_id, tenant_id, user_id)
        ON DELETE CASCADE;

CREATE INDEX idx_agent_sessions_owner_expiry
    ON agent.sessions(tenant_id, user_id, expires_at);

CREATE INDEX idx_agent_runs_owner_session_turn
    ON agent.analysis_runs(tenant_id, user_id, session_id, turn_index DESC);

CREATE INDEX idx_agent_runs_expiry ON agent.analysis_runs(expires_at);
CREATE INDEX idx_agent_feedback_expiry ON agent.feedback(expires_at);
