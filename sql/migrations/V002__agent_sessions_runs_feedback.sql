CREATE SCHEMA IF NOT EXISTS agent;

CREATE TABLE agent.sessions (
    session_id UUID PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE agent.analysis_runs (
    analysis_id UUID PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES agent.sessions(session_id) ON DELETE CASCADE,
    turn_index INTEGER NOT NULL CHECK (turn_index > 0),
    question TEXT NOT NULL CHECK (length(question) BETWEEN 2 AND 2000),
    status TEXT NOT NULL CHECK (status IN ('completed', 'needs_clarification')),
    response_json JSONB NOT NULL,
    duration_ms DOUBLE PRECISION NOT NULL CHECK (duration_ms >= 0),
    prompt_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    prompt_hash CHAR(64) NOT NULL,
    model_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    planner_version TEXT NOT NULL,
    answer_version TEXT NOT NULL,
    catalog_version TEXT NOT NULL,
    catalog_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (session_id, turn_index)
);

CREATE INDEX idx_agent_analysis_runs_session_created
    ON agent.analysis_runs(session_id, created_at DESC);

CREATE TABLE agent.feedback (
    feedback_id UUID PRIMARY KEY,
    analysis_id UUID NOT NULL REFERENCES agent.analysis_runs(analysis_id) ON DELETE CASCADE,
    rating SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
    comment TEXT CHECK (comment IS NULL OR length(comment) <= 2000),
    correction_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_agent_feedback_analysis ON agent.feedback(analysis_id, created_at DESC);
