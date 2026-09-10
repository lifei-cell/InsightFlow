from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
    AnalysisJobLeaseLostError,
    AnalysisJobNotFoundError,
    AnalysisJobStateConflictError,
    ClaimedAnalysisJob,
    QueueSnapshot,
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
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO agent.analysis_jobs(
                    job_id, tenant_id, user_id, request_json, status, budget_json,
                    steps_json, attempt, retry_of_job_id, analysis_id, cancel_requested,
                    error_code, error_message, created_at, started_at, completed_at,
                    updated_at, expires_at, available_at, recovery_count
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s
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
                    job.available_at,
                    job.recovery_count,
                ),
            )
        return job

    def get_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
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

    def claim_next(
        self,
        worker_id: str,
        lease_token: UUID,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> ClaimedAnalysisJob | None:
        claimed_at = now or datetime.now(UTC)
        lease_expires_at = claimed_at + timedelta(seconds=_valid_lease_seconds(lease_seconds))
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                WITH candidate AS (
                    SELECT job_id, status
                    FROM agent.analysis_jobs
                    WHERE expires_at > %s
                      AND (
                        (status = 'queued' AND available_at <= %s)
                        OR (
                            status IN ('running', 'cancel_requested')
                            AND (lease_expires_at IS NULL OR lease_expires_at <= %s)
                        )
                      )
                    ORDER BY available_at, created_at, job_id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE agent.analysis_jobs AS job
                SET status = CASE
                        WHEN job.cancel_requested THEN 'cancel_requested'
                        ELSE 'running'
                    END,
                    steps_json = CASE
                        WHEN candidate.status IN ('running', 'cancel_requested')
                             AND NOT job.cancel_requested THEN '[]'::JSONB
                        ELSE job.steps_json
                    END,
                    started_at = %s,
                    updated_at = %s,
                    lease_owner = %s,
                    lease_token = %s,
                    lease_expires_at = %s,
                    heartbeat_at = %s,
                    recovery_count = job.recovery_count
                        + CASE WHEN candidate.status IN ('running', 'cancel_requested') THEN 1 ELSE 0 END
                FROM candidate
                WHERE job.job_id = candidate.job_id
                RETURNING job.*, candidate.status AS claimed_status
                """,
                (
                    claimed_at,
                    claimed_at,
                    claimed_at,
                    claimed_at,
                    claimed_at,
                    worker_id,
                    lease_token,
                    lease_expires_at,
                    claimed_at,
                ),
            ).fetchone()
        if row is None:
            return None
        return ClaimedAnalysisJob(
            job=self._to_record(row),
            lease_owner=worker_id,
            lease_token=lease_token,
            lease_expires_at=lease_expires_at,
            recovered=row["claimed_status"] in {"running", "cancel_requested"},
        )

    def queue_snapshot(self, now: datetime | None = None) -> QueueSnapshot:
        observed_at = now or datetime.now(UTC)
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                """
                SELECT COUNT(*), MIN(created_at)
                FROM agent.analysis_jobs
                WHERE status = 'queued' AND expires_at > %s
                """,
                (observed_at,),
            ).fetchone()
        assert row is not None
        oldest = row[1]
        return QueueSnapshot(
            queued_jobs=int(row[0]),
            oldest_wait_seconds=(
                max((observed_at - oldest).total_seconds(), 0.0) if oldest is not None else 0.0
            ),
        )

    def renew_lease(
        self,
        job_id: UUID,
        lease_token: UUID,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> bool:
        renewed_at = now or datetime.now(UTC)
        lease_expires_at = renewed_at + timedelta(seconds=_valid_lease_seconds(lease_seconds))
        with psycopg.connect(self.dsn) as connection:
            updated = connection.execute(
                """
                UPDATE agent.analysis_jobs
                SET heartbeat_at = %s, lease_expires_at = %s, updated_at = %s
                WHERE job_id = %s AND lease_token = %s
                  AND status IN ('running', 'cancel_requested')
                  AND lease_expires_at > %s
                """,
                (
                    renewed_at,
                    lease_expires_at,
                    renewed_at,
                    job_id,
                    lease_token,
                    renewed_at,
                ),
            ).rowcount
        return updated == 1

    def request_cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            current = self._required_row(connection, job_id, principal, for_update=True)
            if current["status"] == "queued":
                row = connection.execute(
                    """
                    UPDATE agent.analysis_jobs
                    SET status = 'cancelled', cancel_requested = TRUE,
                        error_code = 'analysis_cancelled',
                        error_message = 'analysis job was cancelled before execution',
                        completed_at = %s, updated_at = %s
                    WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                    RETURNING *
                    """,
                    (now, now, job_id, principal.tenant_id, principal.user_id),
                ).fetchone()
            elif current["status"] in {"running", "cancel_requested"}:
                row = connection.execute(
                    """
                    UPDATE agent.analysis_jobs
                    SET status = 'cancel_requested', cancel_requested = TRUE, updated_at = %s
                    WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                    RETURNING *
                    """,
                    (now, job_id, principal.tenant_id, principal.user_id),
                ).fetchone()
            else:
                row = current
        assert row is not None
        return self._to_record(row)

    def cancellation_requested(self, job_id: UUID, principal: AuthPrincipal) -> bool:
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                """
                SELECT cancel_requested FROM agent.analysis_jobs
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (job_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        if row is None:
            raise AnalysisJobNotFoundError(str(job_id))
        return bool(row[0])

    def set_plan(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        steps: list[AnalysisStep],
    ) -> None:
        self._update_steps(job_id, principal, lease_token, planned_steps(steps))

    def set_step_status(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        step_id: str,
        status: AnalysisJobStepStatus,
        *,
        occurred_at: datetime,
        duration_ms: float | None = None,
        error_code: str | None = None,
    ) -> None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = self._required_active_lease_row(
                connection, job_id, principal, lease_token, for_update=True
            )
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
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s AND lease_token = %s
                """,
                (
                    Jsonb([step.model_dump(mode="json") for step in steps]),
                    occurred_at,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                    lease_token,
                ),
            )

    def finish_job(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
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
            current = self._required_active_lease_row(
                connection, job_id, principal, lease_token, for_update=True
            )
            steps = terminal_steps(
                [AnalysisJobStep.model_validate(step) for step in current["steps_json"]], now
            )
            row = connection.execute(
                """
                UPDATE agent.analysis_jobs
                SET status = %s, steps_json = %s, analysis_id = %s,
                    error_code = %s, error_message = %s,
                    completed_at = %s, updated_at = %s,
                    lease_owner = NULL, lease_token = NULL,
                    lease_expires_at = NULL, heartbeat_at = NULL
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s AND lease_token = %s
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
                    lease_token,
                ),
            ).fetchone()
        if row is None:
            raise AnalysisJobLeaseLostError(str(job_id))
        return self._to_record(row)

    def requeue_job(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        available_at: datetime,
        *,
        error_code: str,
        error_message: str,
    ) -> AnalysisJobRecord:
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            current = self._required_active_lease_row(
                connection, job_id, principal, lease_token, for_update=True
            )
            if int(current["attempt"]) >= 100:
                raise AnalysisJobStateConflictError("analysis job attempt limit reached")
            row = connection.execute(
                """
                UPDATE agent.analysis_jobs
                SET status = 'queued', steps_json = '[]'::JSONB, attempt = attempt + 1,
                    available_at = %s, started_at = NULL, updated_at = %s,
                    error_code = %s, error_message = %s,
                    lease_owner = NULL, lease_token = NULL,
                    lease_expires_at = NULL, heartbeat_at = NULL
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s AND lease_token = %s
                RETURNING *
                """,
                (
                    available_at,
                    now,
                    error_code,
                    error_message,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                    lease_token,
                ),
            ).fetchone()
        if row is None:
            raise AnalysisJobLeaseLostError(str(job_id))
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
        lease_token: UUID,
        steps: list[AnalysisJobStep],
    ) -> None:
        now = datetime.now(UTC)
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            self._required_active_lease_row(
                connection, job_id, principal, lease_token, for_update=True
            )
            connection.execute(
                """
                UPDATE agent.analysis_jobs SET steps_json = %s, updated_at = %s
                WHERE job_id = %s AND tenant_id = %s AND user_id = %s AND lease_token = %s
                """,
                (
                    Jsonb([step.model_dump(mode="json") for step in steps]),
                    now,
                    job_id,
                    principal.tenant_id,
                    principal.user_id,
                    lease_token,
                ),
            )

    @staticmethod
    def _required_active_lease_row(
        connection: psycopg.Connection[Any],
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        *,
        for_update: bool,
    ) -> dict[str, Any]:
        suffix = " FOR UPDATE" if for_update else ""
        row = connection.execute(
            """
            SELECT * FROM agent.analysis_jobs
            WHERE job_id = %s AND tenant_id = %s AND user_id = %s
              AND lease_token = %s AND lease_expires_at > CURRENT_TIMESTAMP
              AND status IN ('running', 'cancel_requested')
            """
            + suffix,
            (job_id, principal.tenant_id, principal.user_id, lease_token),
        ).fetchone()
        if row is None:
            raise AnalysisJobLeaseLostError(str(job_id))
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
            available_at=row["available_at"],
            recovery_count=row["recovery_count"],
        )


def _valid_lease_seconds(value: float) -> float:
    if not 5 <= value <= 900:
        raise ValueError("lease seconds must be between 5 and 900")
    return value
