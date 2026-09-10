from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from .job_models import AnalysisJobBudget, AnalysisJobRecord
from .job_runner import AgentAnalyzer, AnalysisJobRunner
from .job_store import (
    AnalysisJobNotFoundError,
    AnalysisJobRetryNotAllowedError,
    AnalysisJobStore,
)
from .job_worker import AnalysisJobWorker
from .models import AgentRequest
from .privacy import mask_text
from .security import AuthPrincipal
from .store import RetentionPolicy
from .worker_metrics import WorkerMetrics


class AnalysisJobService:
    """Request-facing job operations. This class never executes analysis work."""

    def __init__(self, store: AnalysisJobStore, retention: RetentionPolicy):
        self.store = store
        self._retention = retention

    def submit(
        self,
        request: AgentRequest,
        budget: AnalysisJobBudget,
        principal: AuthPrincipal,
        *,
        attempt: int = 1,
        retry_of_job_id: UUID | None = None,
    ) -> AnalysisJobRecord:
        now = datetime.now(UTC)
        safe_request = request.model_copy(update={"question": mask_text(request.question)})
        return self.store.create_job(
            AnalysisJobRecord(
                job_id=uuid4(),
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                request=safe_request,
                status="queued",
                budget=budget,
                attempt=attempt,
                retry_of_job_id=retry_of_job_id,
                created_at=now,
                updated_at=now,
                expires_at=self._retention.expires_at(now),
                available_at=now,
            )
        )

    def get(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        return self.store.get_job(job_id, principal)

    def cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        return self.store.request_cancel(job_id, principal)

    def retry(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        budget: AnalysisJobBudget | None = None,
    ) -> AnalysisJobRecord:
        source = self.store.get_job(job_id, principal)
        if source is None:
            raise AnalysisJobNotFoundError(str(job_id))
        if source.status not in {"failed", "cancelled", "timed_out"} or source.attempt >= 100:
            raise AnalysisJobRetryNotAllowedError(source.status)
        return self.submit(
            source.request,
            budget or source.budget,
            principal,
            attempt=source.attempt + 1,
            retry_of_job_id=source.job_id,
        )


class AnalysisJobManager:
    """Compatibility facade combining request operations with an optional embedded worker."""

    def __init__(
        self,
        analyzer_factory: Callable[[], AgentAnalyzer],
        store: AnalysisJobStore,
        retention: RetentionPolicy,
        *,
        max_workers: int = 2,
        start_worker: bool = True,
        poll_seconds: float = 0.02,
        lease_seconds: float = 60,
        heartbeat_seconds: float = 10,
        max_attempts: int = 3,
        retry_base_seconds: float = 1,
        metrics: WorkerMetrics | None = None,
    ):
        self.metrics = metrics or WorkerMetrics()
        self.service = AnalysisJobService(store, retention)
        self.runner = AnalysisJobRunner(
            analyzer_factory,
            store,
            lease_seconds=lease_seconds,
            heartbeat_seconds=heartbeat_seconds,
            max_attempts=max_attempts,
            retry_base_seconds=retry_base_seconds,
            metrics=self.metrics,
        )
        self.worker = AnalysisJobWorker(
            self.runner,
            store,
            max_workers=max_workers,
            poll_seconds=poll_seconds,
            metrics=self.metrics,
        )
        if start_worker:
            self.worker.start()

    @property
    def store(self) -> AnalysisJobStore:
        return self.service.store

    def submit(
        self,
        request: AgentRequest,
        budget: AnalysisJobBudget,
        principal: AuthPrincipal,
        *,
        attempt: int = 1,
        retry_of_job_id: UUID | None = None,
    ) -> AnalysisJobRecord:
        return self.service.submit(
            request,
            budget,
            principal,
            attempt=attempt,
            retry_of_job_id=retry_of_job_id,
        )

    def get(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        return self.service.get(job_id, principal)

    def cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        return self.service.cancel(job_id, principal)

    def retry(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        budget: AnalysisJobBudget | None = None,
    ) -> AnalysisJobRecord:
        return self.service.retry(job_id, principal, budget)

    def shutdown(self, wait: bool = True) -> None:
        self.worker.shutdown(wait=wait)
