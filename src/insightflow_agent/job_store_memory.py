from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import UUID

from .job_models import AnalysisJobRecord, AnalysisJobStatus, AnalysisJobStepStatus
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
from .models import AnalysisStep
from .security import AuthPrincipal


@dataclass(frozen=True)
class _LeaseState:
    owner: str
    token: UUID
    expires_at: datetime
    heartbeat_at: datetime


class InMemoryAnalysisJobStore:
    def __init__(self) -> None:
        self._jobs: dict[UUID, AnalysisJobRecord] = {}
        self._leases: dict[UUID, _LeaseState] = {}
        self._lock = Lock()

    def create_job(self, job: AnalysisJobRecord) -> AnalysisJobRecord:
        with self._lock:
            if job.job_id in self._jobs:
                raise AnalysisJobStateConflictError(str(job.job_id))
            self._jobs[job.job_id] = job.model_copy(deep=True)
            return job.model_copy(deep=True)

    def get_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if (
                job is None
                or job.expires_at <= datetime.now(UTC)
                or not self._owned(job, principal)
            ):
                return None
            return job.model_copy(deep=True)

    def claim_next(
        self,
        worker_id: str,
        lease_token: UUID,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> ClaimedAnalysisJob | None:
        claimed_at = now or datetime.now(UTC)
        expires_at = claimed_at + timedelta(seconds=_valid_lease_seconds(lease_seconds))
        with self._lock:
            candidates = [
                job
                for job in self._jobs.values()
                if job.expires_at > claimed_at
                and (
                    (job.status == "queued" and job.available_at <= claimed_at)
                    or (
                        job.status in {"running", "cancel_requested"}
                        and (
                            job.job_id not in self._leases
                            or self._leases[job.job_id].expires_at <= claimed_at
                        )
                    )
                )
            ]
            if not candidates:
                return None
            job = min(candidates, key=lambda item: (item.available_at, item.created_at, str(item.job_id)))
            recovering = job.status in {"running", "cancel_requested"}
            status: AnalysisJobStatus = "cancel_requested" if job.cancel_requested else "running"
            updated = job.model_copy(
                update={
                    "status": status,
                    "steps": [] if recovering and not job.cancel_requested else job.steps,
                    "started_at": claimed_at,
                    "updated_at": claimed_at,
                    "recovery_count": job.recovery_count + int(recovering),
                }
            )
            lease = _LeaseState(worker_id, lease_token, expires_at, claimed_at)
            self._jobs[job.job_id] = updated
            self._leases[job.job_id] = lease
            return ClaimedAnalysisJob(
                updated.model_copy(deep=True), worker_id, lease_token, expires_at, recovering
            )

    def queue_snapshot(self, now: datetime | None = None) -> QueueSnapshot:
        observed_at = now or datetime.now(UTC)
        with self._lock:
            queued = [
                job
                for job in self._jobs.values()
                if job.status == "queued" and job.expires_at > observed_at
            ]
            oldest = min((job.created_at for job in queued), default=None)
            return QueueSnapshot(
                queued_jobs=len(queued),
                oldest_wait_seconds=(
                    max((observed_at - oldest).total_seconds(), 0.0) if oldest else 0.0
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
        expires_at = renewed_at + timedelta(seconds=_valid_lease_seconds(lease_seconds))
        with self._lock:
            lease = self._leases.get(job_id)
            job = self._jobs.get(job_id)
            if (
                lease is None
                or job is None
                or lease.token != lease_token
                or lease.expires_at <= renewed_at
                or job.status not in {"running", "cancel_requested"}
            ):
                return False
            self._leases[job_id] = _LeaseState(lease.owner, lease.token, expires_at, renewed_at)
            self._jobs[job_id] = job.model_copy(update={"updated_at": renewed_at})
            return True

    def request_cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        with self._lock:
            job = self._required(job_id, principal)
            now = datetime.now(UTC)
            if job.status == "queued":
                job = job.model_copy(
                    update={
                        "status": "cancelled",
                        "cancel_requested": True,
                        "error_code": "analysis_cancelled",
                        "error_message": "analysis job was cancelled before execution",
                        "completed_at": now,
                        "updated_at": now,
                    }
                )
            elif job.status in {"running", "cancel_requested"}:
                job = job.model_copy(
                    update={"status": "cancel_requested", "cancel_requested": True, "updated_at": now}
                )
            self._jobs[job_id] = job
            return job.model_copy(deep=True)

    def cancellation_requested(self, job_id: UUID, principal: AuthPrincipal) -> bool:
        with self._lock:
            return self._required(job_id, principal).cancel_requested

    def set_plan(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        steps: list[AnalysisStep],
    ) -> None:
        with self._lock:
            job = self._required_lease(job_id, principal, lease_token)
            now = datetime.now(UTC)
            self._jobs[job_id] = job.model_copy(
                update={"steps": planned_steps(steps), "updated_at": now}
            )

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
        with self._lock:
            job = self._required_lease(job_id, principal, lease_token, occurred_at)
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
        lease_token: UUID,
        status: AnalysisJobStatus,
        *,
        analysis_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJobRecord:
        if status not in {"completed", "failed", "cancelled", "timed_out"}:
            raise ValueError("finish_job requires a terminal status")
        with self._lock:
            now = datetime.now(UTC)
            job = self._required_lease(job_id, principal, lease_token, now)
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
            self._leases.pop(job_id, None)
            return job.model_copy(deep=True)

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
        with self._lock:
            job = self._required_lease(job_id, principal, lease_token)
            if job.attempt >= 100:
                raise AnalysisJobStateConflictError("analysis job attempt limit reached")
            now = datetime.now(UTC)
            job = job.model_copy(
                update={
                    "status": "queued",
                    "steps": [],
                    "attempt": job.attempt + 1,
                    "available_at": available_at,
                    "started_at": None,
                    "updated_at": now,
                    "error_code": error_code,
                    "error_message": error_message,
                }
            )
            self._jobs[job_id] = job
            self._leases.pop(job_id, None)
            return job.model_copy(deep=True)

    def purge_expired(self, now: datetime | None = None) -> int:
        with self._lock:
            return self._purge_locked(now or datetime.now(UTC))

    @staticmethod
    def _owned(job: AnalysisJobRecord, principal: AuthPrincipal) -> bool:
        return (job.tenant_id, job.user_id) == (principal.tenant_id, principal.user_id)

    def _required(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        job = self._jobs.get(job_id)
        if job is None or job.expires_at <= datetime.now(UTC) or not self._owned(job, principal):
            raise AnalysisJobNotFoundError(str(job_id))
        return job

    def _required_lease(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        now: datetime | None = None,
    ) -> AnalysisJobRecord:
        job = self._required(job_id, principal)
        lease = self._leases.get(job_id)
        checked_at = now or datetime.now(UTC)
        if (
            lease is None
            or lease.token != lease_token
            or lease.expires_at <= checked_at
            or job.status not in {"running", "cancel_requested"}
        ):
            raise AnalysisJobLeaseLostError(str(job_id))
        return job

    def _purge_locked(self, now: datetime) -> int:
        expired = [job_id for job_id, job in self._jobs.items() if job.expires_at <= now]
        for job_id in expired:
            self._jobs.pop(job_id, None)
            self._leases.pop(job_id, None)
        return len(expired)


def _valid_lease_seconds(value: float) -> float:
    if not 5 <= value <= 900:
        raise ValueError("lease seconds must be between 5 and 900")
    return value
