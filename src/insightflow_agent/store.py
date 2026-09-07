from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock
from typing import Protocol
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import AgentResponse, AnalysisRunRecord, FeedbackRecord, FeedbackRequest


class RunNotFoundError(LookupError):
    """Raised when an analysis run does not exist."""


class AgentRunStore(Protocol):
    def record(self, response: AgentResponse) -> AnalysisRunRecord: ...

    def latest_completed(self, session_id: UUID) -> AnalysisRunRecord | None: ...

    def get_run(self, analysis_id: str) -> AnalysisRunRecord | None: ...

    def list_runs(self, session_id: UUID, limit: int = 20) -> list[AnalysisRunRecord]: ...

    def add_feedback(self, analysis_id: str, request: FeedbackRequest) -> FeedbackRecord: ...


class InMemoryAgentRunStore:
    def __init__(self) -> None:
        self._runs: dict[str, AnalysisRunRecord] = {}
        self._session_runs: dict[UUID, list[str]] = {}
        self._feedback: dict[UUID, FeedbackRecord] = {}
        self._lock = Lock()

    def record(self, response: AgentResponse) -> AnalysisRunRecord:
        with self._lock:
            run_ids = self._session_runs.setdefault(response.session_id, [])
            record = AnalysisRunRecord(
                analysis_id=response.analysis_id,
                session_id=response.session_id,
                turn_index=len(run_ids) + 1,
                question=response.question,
                status=response.status,
                duration_ms=response.duration_ms,
                response=response,
                versions=response.versions,
                created_at=datetime.now(UTC),
            )
            self._runs[record.analysis_id] = record
            run_ids.append(record.analysis_id)
            return record

    def latest_completed(self, session_id: UUID) -> AnalysisRunRecord | None:
        for analysis_id in reversed(self._session_runs.get(session_id, [])):
            record = self._runs[analysis_id]
            if record.status == "completed":
                return record
        return None

    def get_run(self, analysis_id: str) -> AnalysisRunRecord | None:
        return self._runs.get(analysis_id)

    def list_runs(self, session_id: UUID, limit: int = 20) -> list[AnalysisRunRecord]:
        run_ids = self._session_runs.get(session_id, [])[-limit:]
        return [self._runs[analysis_id] for analysis_id in run_ids]

    def add_feedback(self, analysis_id: str, request: FeedbackRequest) -> FeedbackRecord:
        if analysis_id not in self._runs:
            raise RunNotFoundError(analysis_id)
        record = FeedbackRecord(
            feedback_id=uuid4(),
            analysis_id=analysis_id,
            rating=request.rating,
            comment=request.comment,
            correction=request.correction,
            created_at=datetime.now(UTC),
        )
        self._feedback[record.feedback_id] = record
        return record


class PostgresAgentRunStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def record(self, response: AgentResponse) -> AnalysisRunRecord:
        created_at = datetime.now(UTC)
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO agent.sessions(session_id) VALUES (%s)
                ON CONFLICT (session_id) DO UPDATE SET updated_at = CURRENT_TIMESTAMP
                """,
                (response.session_id,),
            )
            connection.execute(
                "SELECT session_id FROM agent.sessions WHERE session_id = %s FOR UPDATE",
                (response.session_id,),
            )
            row = connection.execute(
                "SELECT COALESCE(MAX(turn_index), 0) + 1 FROM agent.analysis_runs WHERE session_id = %s",
                (response.session_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("failed to allocate agent session turn index")
            turn_index = int(row[0])
            connection.execute(
                """
                INSERT INTO agent.analysis_runs(
                    analysis_id, session_id, turn_index, question, status, response_json,
                    duration_ms,
                    prompt_id, prompt_version, prompt_hash, model_id, model_version,
                    parser_version, planner_version,
                    answer_version, catalog_version, catalog_hash, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    UUID(response.analysis_id),
                    response.session_id,
                    turn_index,
                    response.question,
                    response.status,
                    Jsonb(response.model_dump(mode="json")),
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
                ),
            )
        return AnalysisRunRecord(
            analysis_id=response.analysis_id,
            session_id=response.session_id,
            turn_index=turn_index,
            question=response.question,
            status=response.status,
            duration_ms=response.duration_ms,
            response=response,
            versions=response.versions,
            created_at=created_at,
        )

    def latest_completed(self, session_id: UUID) -> AnalysisRunRecord | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT * FROM agent.analysis_runs
                WHERE session_id = %s AND status = 'completed'
                ORDER BY turn_index DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        return self._to_record(row) if row else None

    def get_run(self, analysis_id: str) -> AnalysisRunRecord | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM agent.analysis_runs WHERE analysis_id = %s", (UUID(analysis_id),)
            ).fetchone()
        return self._to_record(row) if row else None

    def list_runs(self, session_id: UUID, limit: int = 20) -> list[AnalysisRunRecord]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM (
                    SELECT * FROM agent.analysis_runs WHERE session_id = %s
                    ORDER BY turn_index DESC LIMIT %s
                ) recent
                ORDER BY turn_index ASC
                """,
                (session_id, limit),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def add_feedback(self, analysis_id: str, request: FeedbackRequest) -> FeedbackRecord:
        feedback_id = uuid4()
        created_at = datetime.now(UTC)
        try:
            with psycopg.connect(self.dsn) as connection:
                row = connection.execute(
                    """
                    INSERT INTO agent.feedback(
                        feedback_id, analysis_id, rating, comment, correction_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING feedback_id
                    """,
                    (
                        feedback_id,
                        UUID(analysis_id),
                        request.rating,
                        request.comment,
                        Jsonb(request.correction) if request.correction is not None else None,
                        created_at,
                    ),
                ).fetchone()
        except psycopg.errors.ForeignKeyViolation as exc:
            raise RunNotFoundError(analysis_id) from exc
        if row is None:
            raise RunNotFoundError(analysis_id)
        return FeedbackRecord(
            feedback_id=feedback_id,
            analysis_id=analysis_id,
            rating=request.rating,
            comment=request.comment,
            correction=request.correction,
            created_at=created_at,
        )

    @staticmethod
    def _to_record(row: dict) -> AnalysisRunRecord:
        response = AgentResponse.model_validate(row["response_json"])
        return AnalysisRunRecord(
            analysis_id=str(row["analysis_id"]),
            session_id=row["session_id"],
            turn_index=row["turn_index"],
            question=row["question"],
            status=row["status"],
            duration_ms=response.duration_ms,
            response=response,
            versions=response.versions,
            created_at=row["created_at"],
        )
