from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import AgentResponse, AnalysisRunRecord, FeedbackRecord, FeedbackRequest
from .privacy import sanitize_agent_response, sanitize_feedback
from .security import INTERNAL_PRINCIPAL, AuthPrincipal
from .store import (
    HistoryPageSlice,
    IdempotencyConflictError,
    PurgeResult,
    RetentionPolicy,
    RunNotFoundError,
    RunPageSlice,
    SessionAccessDeniedError,
    feedback_hash,
    validate_idempotency_key,
)


class PostgresAgentRunStore:
    def __init__(self, dsn: str, retention: RetentionPolicy | None = None):
        self.dsn = dsn
        self.retention = retention or RetentionPolicy()

    def assert_session_access(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> None:
        self.purge_expired()
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                "SELECT tenant_id, user_id FROM agent.sessions WHERE session_id = %s",
                (session_id,),
            ).fetchone()
        if row is not None and row != (principal.tenant_id, principal.user_id):
            raise SessionAccessDeniedError(str(session_id))

    def record(
        self,
        response: AgentResponse,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
        source_job_id: UUID | None = None,
    ) -> AnalysisRunRecord:
        created_at = datetime.now(UTC)
        expires_at = self.retention.expires_at(created_at)
        sanitized = sanitize_agent_response(response)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            if source_job_id is not None:
                existing = connection.execute(
                    """
                    SELECT * FROM agent.analysis_runs
                    WHERE source_job_id = %s AND tenant_id = %s AND user_id = %s
                    """,
                    (source_job_id, principal.tenant_id, principal.user_id),
                ).fetchone()
                if existing is not None:
                    return self._to_record(existing)
            connection.execute(
                """
                INSERT INTO agent.sessions(session_id, tenant_id, user_id, expires_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (session_id) DO NOTHING
                """,
                (response.session_id, principal.tenant_id, principal.user_id, expires_at),
            )
            owner = connection.execute(
                """
                SELECT tenant_id, user_id FROM agent.sessions
                WHERE session_id = %s FOR UPDATE
                """,
                (response.session_id,),
            ).fetchone()
            if owner is None or (owner["tenant_id"], owner["user_id"]) != (
                principal.tenant_id,
                principal.user_id,
            ):
                raise SessionAccessDeniedError(str(response.session_id))
            connection.execute(
                """
                UPDATE agent.sessions SET updated_at = %s, expires_at = %s
                WHERE session_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (
                    created_at,
                    expires_at,
                    response.session_id,
                    principal.tenant_id,
                    principal.user_id,
                ),
            )
            row = connection.execute(
                """
                SELECT COALESCE(MAX(turn_index), 0) + 1 AS next_turn FROM agent.analysis_runs
                WHERE session_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (response.session_id, principal.tenant_id, principal.user_id),
            ).fetchone()
            if row is None:
                raise RuntimeError("failed to allocate agent session turn index")
            turn_index = int(row["next_turn"])
            inserted = connection.execute(
                """
                INSERT INTO agent.analysis_runs(
                    analysis_id, session_id, tenant_id, user_id, turn_index, question,
                    status, response_json, duration_ms,
                    prompt_id, prompt_version, prompt_hash, model_id, model_version,
                    parser_version, planner_version, answer_version,
                    catalog_version, catalog_hash, created_at, expires_at, source_job_id
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (source_job_id) WHERE source_job_id IS NOT NULL DO NOTHING
                RETURNING analysis_id
                """,
                (
                    UUID(response.analysis_id),
                    response.session_id,
                    principal.tenant_id,
                    principal.user_id,
                    turn_index,
                    sanitized.question,
                    response.status,
                    Jsonb(sanitized.model_dump(mode="json")),
                    response.duration_ms,
                    response.versions.prompt_id,
                    response.versions.prompt_version,
                    response.versions.prompt_hash,
                    response.versions.model_id,
                    response.versions.model_version,
                    response.versions.parser_version,
                    response.versions.planner_version,
                    response.versions.answer_version,
                    response.versions.catalog_version,
                    response.versions.catalog_hash,
                    created_at,
                    expires_at,
                    source_job_id,
                ),
            ).fetchone()
            if inserted is None and source_job_id is not None:
                existing = connection.execute(
                    "SELECT * FROM agent.analysis_runs WHERE source_job_id = %s",
                    (source_job_id,),
                ).fetchone()
                if existing is None:
                    raise RuntimeError("failed to resolve idempotent analysis run")
                return self._to_record(existing)
        return AnalysisRunRecord(
            analysis_id=response.analysis_id,
            session_id=response.session_id,
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            turn_index=turn_index,
            question=sanitized.question,
            status=response.status,
            duration_ms=response.duration_ms,
            response=sanitized,
            versions=response.versions,
            created_at=created_at,
            expires_at=expires_at,
            source_job_id=source_job_id,
        )

    def latest_completed(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None:
        self.assert_session_access(session_id, principal)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT * FROM agent.analysis_runs
                WHERE session_id = %s AND tenant_id = %s AND user_id = %s
                  AND status = 'completed' AND expires_at > CURRENT_TIMESTAMP
                ORDER BY turn_index DESC LIMIT 1
                """,
                (session_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        return self._to_record(row) if row else None

    def get_run(
        self, analysis_id: str, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None:
        self.purge_expired()
        try:
            run_id = UUID(analysis_id)
        except ValueError:
            return None
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT * FROM agent.analysis_runs
                WHERE analysis_id = %s AND tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (run_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        return self._to_record(row) if row else None

    def list_runs(
        self,
        session_id: UUID,
        limit: int = 20,
        before_turn: int | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> RunPageSlice:
        self.assert_session_access(session_id, principal)
        clause = " AND turn_index < %s" if before_turn is not None else ""
        params: tuple[object, ...] = (session_id, principal.tenant_id, principal.user_id)
        if before_turn is not None:
            params += (before_turn,)
        params += (limit + 1,)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM agent.analysis_runs
                WHERE session_id = %s AND tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP{clause}
                ORDER BY turn_index DESC LIMIT %s
                """,  # noqa: S608 -- only a fixed internal clause is interpolated
                params,
            ).fetchall()
        return RunPageSlice(
            items=[self._to_record(row) for row in rows[:limit]],
            has_more=len(rows) > limit,
        )

    def add_feedback(
        self,
        analysis_id: str,
        request: FeedbackRequest,
        idempotency_key: str,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> FeedbackRecord:
        validate_idempotency_key(idempotency_key)
        request_hash = feedback_hash(analysis_id, request)
        sanitized = sanitize_feedback(request)
        created_at = datetime.now(UTC)
        self.purge_expired(created_at)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            run = connection.execute(
                """
                SELECT expires_at FROM agent.analysis_runs
                WHERE analysis_id = %s AND tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (UUID(analysis_id), principal.tenant_id, principal.user_id),
            ).fetchone()
            if run is None:
                raise RunNotFoundError(analysis_id)
            feedback_id = uuid4()
            row = connection.execute(
                """
                INSERT INTO agent.feedback(
                    feedback_id, analysis_id, tenant_id, user_id, idempotency_key,
                    request_hash, rating, comment, correction_json, created_at, expires_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, user_id, idempotency_key) DO NOTHING
                RETURNING *
                """,
                (
                    feedback_id,
                    UUID(analysis_id),
                    principal.tenant_id,
                    principal.user_id,
                    idempotency_key,
                    request_hash,
                    sanitized.rating,
                    sanitized.comment,
                    Jsonb(sanitized.correction) if sanitized.correction is not None else None,
                    created_at,
                    run["expires_at"],
                ),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    """
                    SELECT * FROM agent.feedback
                    WHERE tenant_id = %s AND user_id = %s AND idempotency_key = %s
                    """,
                    (principal.tenant_id, principal.user_id, idempotency_key),
                ).fetchone()
                if row is None or str(row["request_hash"]).strip() != request_hash:
                    raise IdempotencyConflictError(idempotency_key)
        return self._to_feedback(row)

    def list_history(
        self,
        limit: int = 20,
        before: tuple[datetime, str] | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> HistoryPageSlice:
        self.purge_expired()
        clause = ""
        params: tuple[object, ...] = (principal.tenant_id, principal.user_id)
        if before is not None:
            clause = " AND (created_at, analysis_id) < (%s, %s)"
            params += (before[0], UUID(before[1]))
        params += (limit + 1,)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM agent.analysis_runs
                WHERE tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP{clause}
                ORDER BY created_at DESC, analysis_id DESC LIMIT %s
                """,  # noqa: S608 -- only a fixed internal clause is interpolated
                params,
            ).fetchall()
        return HistoryPageSlice(
            items=[self._to_record(row) for row in rows[:limit]],
            has_more=len(rows) > limit,
        )

    def purge_expired(self, now: datetime | None = None) -> PurgeResult:
        cutoff = now or datetime.now(UTC)
        with psycopg.connect(self.dsn) as connection:
            feedback = connection.execute(
                "DELETE FROM agent.feedback WHERE expires_at <= %s", (cutoff,)
            ).rowcount
            runs = connection.execute(
                "DELETE FROM agent.analysis_runs WHERE expires_at <= %s", (cutoff,)
            ).rowcount
            sessions = connection.execute(
                "DELETE FROM agent.sessions WHERE expires_at <= %s", (cutoff,)
            ).rowcount
        return PurgeResult(sessions=sessions, runs=runs, feedback=feedback)

    @staticmethod
    def _to_record(row: dict) -> AnalysisRunRecord:
        response = AgentResponse.model_validate(row["response_json"])
        return AnalysisRunRecord(
            analysis_id=str(row["analysis_id"]),
            session_id=row["session_id"],
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            turn_index=row["turn_index"],
            question=row["question"],
            status=row["status"],
            duration_ms=response.duration_ms,
            response=response,
            versions=response.versions,
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            source_job_id=row.get("source_job_id"),
        )

    @staticmethod
    def _to_feedback(row: dict) -> FeedbackRecord:
        return FeedbackRecord(
            feedback_id=row["feedback_id"],
            analysis_id=str(row["analysis_id"]),
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            idempotency_key=row["idempotency_key"],
            rating=row["rating"],
            comment=row["comment"],
            correction=row["correction_json"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )
