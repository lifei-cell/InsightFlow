from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .job_models import (
    AnalysisJobBudget,
    AnalysisJobRecord,
    AnalysisJobStatus,
    AnalysisJobStep,
    AnalysisJobStepStatus,
)
from .job_store import (
    AnalysisJobNotFoundError,
    AnalysisJobStateConflictError,
    changed_step,
    planned_steps,
    terminal_steps,
)
from .models import AgentRequest, AnalysisStep
from .security import AuthPrincipal


class PostgresAnalysisJobStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def create_job(self, job: AnalysisJobRecord) -> AnalysisJobRecord:
        self.purge_expired()
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO agent.analysis_jobs(
                    job_id, tenant_id, user_id, request_json, status, budget_json,
                    steps_json, attempt, retry_of_job_id, analysis_id, cancel_requested,
                    error_code, error_message, created_at, started_at, completed_at,
                    updated_at, expires_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                """,
                (
                    job.job_id,
                    job.tenant_id,
                    job.user_id,
                    Jsonb(job.request.model_dump(mode="json")),
                    job.status,
                    Jsonb(job.budget.model_dump(mode="json")),
                    Jsonb([]),
                    job.attempt,
                    job.retry_of_job_id,
                    UUID(job.analysis_id) if job.analysis_id else None,
                    job.cancel_requested,
                    job.error_code,
                    job.error_message,
                    job.created_at,
                    job.started_at,
                    job.completed_at,
                    job.updated_at,
                    job.expires_at,
                ),
            )
        return job

    def get_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        self.purge_expired()
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT * FROM agent.analysis_jobs
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (job_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        return self._to_record(row) if row else None

    def claim_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                UPDATE agent.analysis_jobs
                SET status = 'running', started_at = %s, updated_at = %s
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                  AND status = 'queued' AND expires_at > CURRENT_TIMESTAMP
                RETURNING *
                """,
                (now, now, job_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        return self._to_record(row) if row else None

    def request_cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = self._required_row(connection, job_id, principal, for_update=True)
            if row["status"] in {"queued", "running", "cancel_requested"}:
                now = datetime.now(UTC)
                updated = connection.execute(
                    """
                    UPDATE agent.analysis_jobs
                    SET status = 'cancel_requested', cancel_requested = TRUE, updated_at = %s
                    WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                    RETURNING *
                    """,
                    (now, job_id, principal.tenant_id, principal.user_id),
                ).fetchone()
                assert updated is not None
                row = updated
        return self._to_record(row)

    def cancellation_requested(self, job_id: UUID, principal: AuthPrincipal) -> bool:
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                """
                SELECT cancel_requested FROM agent.analysis_jobs
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (job_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        if row is None:
            raise AnalysisJobNotFoundError(str(job_id))
        return bool(row[0])

    def set_plan(
        self, job_id: UUID, principal: AuthPrincipal, steps: list[AnalysisStep]
    ) -> None:
        self._update_steps(job_id, principal, planned_steps(steps))

    def set_step_status(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        step_id: str,
        status: AnalysisJobStepStatus,
        *,
        occurred_at: datetime,
        duration_ms: float | None = None,
        error_code: str | None = None,
    ) -> None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = self._required_active_row(connection, job_id, principal)
            steps = [AnalysisJobStep.model_validate(step) for step in row["steps_json"]]
            steps = changed_step(
                steps,
                step_id,
                status,
                occurred_at=occurred_at,
                duration_ms=duration_ms,
                error_code=error_code,
            )
            connection.execute(
                """
                UPDATE agent.analysis_jobs SET steps_json = %s, updated_at = %s
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (
                    Jsonb([step.model_dump(mode="json") for step in steps]),
                    occurred_at,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                ),
            )

    def finish_job(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        status: AnalysisJobStatus,
        *,
        analysis_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJobRecord:
        if status not in {"completed", "failed", "cancelled", "timed_out"}:
            raise ValueError("finish_job requires a terminal status")
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            current = self._required_row(connection, job_id, principal, for_update=True)
            if current["status"] in {"completed", "failed", "cancelled", "timed_out"}:
                return self._to_record(current)
            steps = terminal_steps(
                [AnalysisJobStep.model_validate(step) for step in current["steps_json"]], now
            )
            row = connection.execute(
                """
                UPDATE agent.analysis_jobs
                SET status = %s, steps_json = %s, analysis_id = %s,
                    error_code = %s, error_message = %s,
                    completed_at = %s, updated_at = %s
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                RETURNING *
                """,
                (
                    status,
                    Jsonb([step.model_dump(mode="json") for step in steps]),
                    UUID(analysis_id) if analysis_id else None,
                    error_code,
                    error_message,
                    now,
                    now,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                ),
            ).fetchone()
            assert row is not None
        return self._to_record(row)

    def purge_expired(self, now: datetime | None = None) -> int:
        cutoff = now or datetime.now(UTC)
        with psycopg.connect(self.dsn) as connection:
            return connection.execute(
                "DELETE FROM agent.analysis_jobs WHERE expires_at <= %s", (cutoff,)
            ).rowcount

    def _update_steps(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        steps: list[AnalysisJobStep],
    ) -> None:
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            self._required_active_row(connection, job_id, principal)
            connection.execute(
                """
                UPDATE agent.analysis_jobs SET steps_json = %s, updated_at = %s
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (
                    Jsonb([step.model_dump(mode="json") for step in steps]),
                    now,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                ),
            )

    def _required_active_row(
        self,
        connection: psycopg.Connection[Any],
        job_id: UUID,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        row = self._required_row(connection, job_id, principal, for_update=True)
        if row["status"] not in {"running", "cancel_requested"}:
            raise AnalysisJobStateConflictError(f"job is not active: {row['status']}")
        return row

    @staticmethod
    def _required_row(
        connection: psycopg.Connection[Any],
        job_id: UUID,
        principal: AuthPrincipal,
        *,
        for_update: bool,
    ) -> dict[str, Any]:
        suffix = " FOR UPDATE" if for_update else ""
        row = connection.execute(
            """
            SELECT * FROM agent.analysis_jobs
            WHERE job_id = %s AND tenant_id = %s AND user_id = %s
              AND expires_at > CURRENT_TIMESTAMP
            """
            + suffix,
            (job_id, principal.tenant_id, principal.user_id),
        ).fetchone()
        if row is None:
            raise AnalysisJobNotFoundError(str(job_id))
        return row

    @staticmethod
    def _to_record(row: dict[str, Any]) -> AnalysisJobRecord:
        return AnalysisJobRecord(
            job_id=row["job_id"],
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            request=AgentRequest.model_validate(row["request_json"]),
            status=row["status"],
            budget=AnalysisJobBudget.model_validate(row["budget_json"]),
            steps=[AnalysisJobStep.model_validate(step) for step in row["steps_json"]],
            attempt=row["attempt"],
            retry_of_job_id=row["retry_of_job_id"],
            analysis_id=str(row["analysis_id"]) if row["analysis_id"] else None,
            cancel_requested=row["cancel_requested"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            updated_at=row["updated_at"],
            expires_at=row["expires_at"],
        )
