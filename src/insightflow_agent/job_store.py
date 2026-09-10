from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from .job_models import (
    AnalysisJobRecord,
    AnalysisJobStatus,
    AnalysisJobStep,
    AnalysisJobStepStatus,
)
from .models import AnalysisStep
from .security import AuthPrincipal


class AnalysisJobNotFoundError(LookupError):
    """Raised when a job is absent or belongs to another principal."""


class AnalysisJobStateConflictError(RuntimeError):
    """Raised when a requested job transition is no longer valid."""


class AnalysisJobRetryNotAllowedError(RuntimeError):
    """Raised when retry is requested for a non-retryable job."""


class AnalysisJobLeaseLostError(RuntimeError):
    """Raised when a stale worker attempts to mutate a leased job."""


@dataclass(frozen=True)
class ClaimedAnalysisJob:
    job: AnalysisJobRecord
    lease_owner: str
    lease_token: UUID
    lease_expires_at: datetime
    recovered: bool = False


@dataclass(frozen=True)
class QueueSnapshot:
    queued_jobs: int
    oldest_wait_seconds: float


class AnalysisJobStore(Protocol):
    def create_job(self, job: AnalysisJobRecord) -> AnalysisJobRecord: ...

    def get_job(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None: ...

    def claim_next(
        self,
        worker_id: str,
        lease_token: UUID,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> ClaimedAnalysisJob | None: ...

    def renew_lease(
        self,
        job_id: UUID,
        lease_token: UUID,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> bool: ...

    def queue_snapshot(self, now: datetime | None = None) -> QueueSnapshot: ...

    def request_cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord: ...

    def cancellation_requested(self, job_id: UUID, principal: AuthPrincipal) -> bool: ...

    def set_plan(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        steps: list[AnalysisStep],
    ) -> None: ...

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
    ) -> None: ...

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
    ) -> AnalysisJobRecord: ...

    def requeue_job(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        available_at: datetime,
        *,
        error_code: str,
        error_message: str,
    ) -> AnalysisJobRecord: ...

    def purge_expired(self, now: datetime | None = None) -> int: ...


def planned_steps(steps: list[AnalysisStep]) -> list[AnalysisJobStep]:
    return [
        AnalysisJobStep(
            step_id=step.step_id,
            operation=step.operation,
            purpose=step.purpose,
        )
        for step in steps
    ]


def changed_step(
    steps: list[AnalysisJobStep],
    step_id: str,
    status: AnalysisJobStepStatus,
    *,
    occurred_at: datetime,
    duration_ms: float | None,
    error_code: str | None,
) -> list[AnalysisJobStep]:
    updated: list[AnalysisJobStep] = []
    found = False
    for step in steps:
        if step.step_id != step_id:
            updated.append(step)
            continue
        found = True
        values: dict[str, object] = {"status": status}
        if status == "running":
            values["started_at"] = occurred_at
        elif status in {"completed", "failed", "skipped"}:
            values["completed_at"] = occurred_at
            values["duration_ms"] = duration_ms
            values["error_code"] = error_code
        updated.append(step.model_copy(update=values))
    if not found:
        raise AnalysisJobStateConflictError(f"unknown analysis job step: {step_id}")
    return updated


def terminal_steps(steps: list[AnalysisJobStep], completed_at: datetime) -> list[AnalysisJobStep]:
    return [
        step.model_copy(
            update={
                "status": "skipped",
                "completed_at": completed_at,
                "error_code": "job_finished_before_step",
            }
        )
        if step.status in {"queued", "running"}
        else step
        for step in steps
    ]
