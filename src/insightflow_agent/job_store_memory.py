from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock
from uuid import UUID

from .job_models import AnalysisJobRecord, AnalysisJobStatus, AnalysisJobStepStatus
from .job_store import (
    AnalysisJobNotFoundError,
    AnalysisJobStateConflictError,
    changed_step,
    planned_steps,
    terminal_steps,
)
from .models import AnalysisStep
from .security import AuthPrincipal


class InMemoryAnalysisJobStore:
    def __init__(self) -> None:
        self._jobs: dict[UUID, AnalysisJobRecord] = {}
        self._lock = Lock()

    def create_job(self, job: AnalysisJobRecord) -> AnalysisJobRecord:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            if job.job_id in self._jobs:
                raise AnalysisJobStateConflictError(str(job.job_id))
            self._jobs[job.job_id] = job.model_copy(deep=True)
            return job.model_copy(deep=True)

    def get_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            job = self._jobs.get(job_id)
            if job is None or not self._owned(job, principal):
                return None
            return job.model_copy(deep=True)

    def claim_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        with self._lock:
            job = self._required(job_id, principal)
            if job.status != "queued":
                return None
            now = datetime.now(UTC)
            job = job.model_copy(update={"status": "running", "started_at": now, "updated_at": now})
            self._jobs[job_id] = job
            return job.model_copy(deep=True)

    def request_cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        with self._lock:
            job = self._required(job_id, principal)
            if job.status in {"queued", "running", "cancel_requested"}:
                now = datetime.now(UTC)
                job = job.model_copy(
                    update={"status": "cancel_requested", "cancel_requested": True, "updated_at": now}
                )
                self._jobs[job_id] = job
            return job.model_copy(deep=True)

    def cancellation_requested(self, job_id: UUID, principal: AuthPrincipal) -> bool:
        with self._lock:
            job = self._required(job_id, principal)
            return job.cancel_requested

    def set_plan(
        self, job_id: UUID, principal: AuthPrincipal, steps: list[AnalysisStep]
    ) -> None:
        with self._lock:
            job = self._required_active(job_id, principal)
            now = datetime.now(UTC)
            self._jobs[job_id] = job.model_copy(
                update={"steps": planned_steps(steps), "updated_at": now}
            )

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
        with self._lock:
            job = self._required_active(job_id, principal)
            steps = changed_step(
                job.steps,
                step_id,
                status,
                occurred_at=occurred_at,
                duration_ms=duration_ms,
                error_code=error_code,
            )
            self._jobs[job_id] = job.model_copy(update={"steps": steps, "updated_at": occurred_at})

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
        with self._lock:
            job = self._required(job_id, principal)
            if job.status in {"completed", "failed", "cancelled", "timed_out"}:
                return job.model_copy(deep=True)
            now = datetime.now(UTC)
            job = job.model_copy(
                update={
                    "status": status,
                    "steps": terminal_steps(job.steps, now),
                    "analysis_id": analysis_id,
                    "error_code": error_code,
                    "error_message": error_message,
                    "completed_at": now,
                    "updated_at": now,
                }
            )
            self._jobs[job_id] = job
            return job.model_copy(deep=True)

    def purge_expired(self, now: datetime | None = None) -> int:
        with self._lock:
            return self._purge_locked(now or datetime.now(UTC))

    @staticmethod
    def _owned(job: AnalysisJobRecord, principal: AuthPrincipal) -> bool:
        return (job.tenant_id, job.user_id) == (principal.tenant_id, principal.user_id)

    def _required(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        self._purge_locked(datetime.now(UTC))
        job = self._jobs.get(job_id)
        if job is None or not self._owned(job, principal):
            raise AnalysisJobNotFoundError(str(job_id))
        return job

    def _required_active(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        job = self._required(job_id, principal)
        if job.status not in {"running", "cancel_requested"}:
            raise AnalysisJobStateConflictError(f"job is not active: {job.status}")
        return job

    def _purge_locked(self, now: datetime) -> int:
        expired = [job_id for job_id, job in self._jobs.items() if job.expires_at <= now]
        for job_id in expired:
            self._jobs.pop(job_id, None)
        return len(expired)
