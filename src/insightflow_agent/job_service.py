from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from threading import Event, Lock
from typing import Protocol
from uuid import UUID, uuid4

from insightflow_query.errors import QueryExecutionError, SemanticQueryError

from .execution import (
    AnalysisBudgetExceededError,
    AnalysisCancelledError,
    AnalysisExecutionControl,
    AnalysisExecutionObserver,
)
from .job_models import (
    AnalysisJobBudget,
    AnalysisJobRecord,
    AnalysisJobStatus,
    AnalysisJobStepStatus,
)
from .job_store import (
    AnalysisJobNotFoundError,
    AnalysisJobRetryNotAllowedError,
    AnalysisJobStore,
)
from .models import AgentRequest, AgentResponse, AnalysisStep
from .privacy import mask_text
from .security import AuthPrincipal
from .store import RetentionPolicy, SessionAccessDeniedError

LOGGER = logging.getLogger("insightflow.analysis_jobs")


class AgentAnalyzer(Protocol):
    def analyze(
        self,
        request: AgentRequest,
        principal: AuthPrincipal,
        execution_control: AnalysisExecutionControl | None = None,
    ) -> AgentResponse: ...


class _JobObserver(AnalysisExecutionObserver):
    def __init__(self, store: AnalysisJobStore, job_id: UUID, principal: AuthPrincipal):
        self._store = store
        self._job_id = job_id
        self._principal = principal

    def plan_created(self, steps: list[AnalysisStep]) -> None:
        self._store.set_plan(self._job_id, self._principal, steps)

    def step_started(self, step: AnalysisStep) -> None:
        self._set(step, "running")

    def step_completed(self, step: AnalysisStep, duration_ms: float) -> None:
        self._set(step, "completed", duration_ms=duration_ms)

    def step_failed(self, step: AnalysisStep, code: str, duration_ms: float) -> None:
        self._set(step, "failed", duration_ms=duration_ms, error_code=code)

    def step_skipped(self, step: AnalysisStep, code: str) -> None:
        self._set(step, "skipped", error_code=code)

    def _set(
        self,
        step: AnalysisStep,
        status: AnalysisJobStepStatus,
        *,
        duration_ms: float | None = None,
        error_code: str | None = None,
    ) -> None:
        self._store.set_step_status(
            self._job_id,
            self._principal,
            step.step_id,
            status,
            occurred_at=datetime.now(UTC),
            duration_ms=duration_ms,
            error_code=error_code,
        )


class AnalysisJobManager:
    def __init__(
        self,
        analyzer_factory: Callable[[], AgentAnalyzer],
        store: AnalysisJobStore,
        retention: RetentionPolicy,
        *,
        max_workers: int = 2,
    ) -> None:
        if not 1 <= max_workers <= 16:
            raise ValueError("analysis job workers must be between 1 and 16")
        self._analyzer_factory = analyzer_factory
        self.store = store
        self._retention = retention
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="insightflow-analysis",
        )
        self._events: dict[UUID, Event] = {}
        self._futures: dict[UUID, Future[None]] = {}
        self._principals: dict[UUID, AuthPrincipal] = {}
        self._lock = Lock()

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
        job = AnalysisJobRecord(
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
        )
        event = Event()
        with self._lock:
            created = self.store.create_job(job)
            self._events[job.job_id] = event
            self._principals[job.job_id] = principal
            self._futures[job.job_id] = self._executor.submit(
                self._run_job,
                job.job_id,
                principal,
                event,
            )
        return created

    def get(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord | None:
        return self.store.get_job(job_id, principal)

    def cancel(self, job_id: UUID, principal: AuthPrincipal) -> AnalysisJobRecord:
        job = self.store.request_cancel(job_id, principal)
        if job.status != "cancel_requested":
            return job
        with self._lock:
            event = self._events.get(job_id)
            future = self._futures.get(job_id)
            if event is not None:
                event.set()
            cancelled_before_start = future.cancel() if future is not None else False
        if cancelled_before_start:
            with self._lock:
                self._events.pop(job_id, None)
                self._futures.pop(job_id, None)
                self._principals.pop(job_id, None)
            return self.store.finish_job(
                job_id,
                principal,
                "cancelled",
                error_code="analysis_cancelled",
                error_message="analysis job was cancelled before execution",
            )
        return self.store.get_job(job_id, principal) or job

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

    def shutdown(self, wait: bool = True) -> None:
        with self._lock:
            active = [
                (job_id, self._principals[job_id], event)
                for job_id, event in self._events.items()
                if job_id in self._principals
            ]
        for job_id, principal, event in active:
            event.set()
            with suppress(AnalysisJobNotFoundError):
                self.store.request_cancel(job_id, principal)
        self._executor.shutdown(wait=wait, cancel_futures=False)

    def _run_job(self, job_id: UUID, principal: AuthPrincipal, event: Event) -> None:
        try:
            job = self.store.claim_job(job_id, principal)
            if job is None:
                if self.store.cancellation_requested(job_id, principal):
                    self._finish(
                        job_id,
                        principal,
                        "cancelled",
                        "analysis_cancelled",
                        "analysis job was cancelled before execution",
                    )
                return
            observer = _JobObserver(self.store, job_id, principal)
            control = AnalysisExecutionControl(
                max_steps=job.budget.max_steps,
                timeout_seconds=job.budget.timeout_seconds,
                cancel_requested=lambda: event.is_set()
                or self.store.cancellation_requested(job_id, principal),
                observer=observer,
            )
            response = self._analyzer_factory().analyze(job.request, principal, control)
            self.store.finish_job(
                job_id,
                principal,
                "completed",
                analysis_id=response.analysis_id,
            )
        except AnalysisCancelledError:
            self._finish(
                job_id,
                principal,
                "cancelled",
                "analysis_cancelled",
                "analysis job was cancelled",
            )
        except AnalysisBudgetExceededError as exc:
            status: AnalysisJobStatus = (
                "timed_out" if exc.code == "total_time_budget_exceeded" else "failed"
            )
            message = (
                "analysis job exceeded its total time budget"
                if status == "timed_out"
                else "analysis plan exceeded its step budget"
            )
            self._finish(job_id, principal, status, exc.code, message)
        except SessionAccessDeniedError:
            self._finish(
                job_id,
                principal,
                "failed",
                "session_not_found",
                "agent session was not found",
            )
        except SemanticQueryError:
            self._finish(
                job_id,
                principal,
                "failed",
                "invalid_analysis_request",
                "analysis request was rejected by semantic controls",
            )
        except QueryExecutionError:
            self._finish(
                job_id,
                principal,
                "failed",
                "query_execution_failed",
                "a controlled query step failed",
            )
        except Exception:
            LOGGER.exception("analysis_job_failed job_id=%s", job_id)
            self._finish(
                job_id,
                principal,
                "failed",
                "analysis_failed",
                "analysis job failed",
            )
        finally:
            with self._lock:
                self._events.pop(job_id, None)
                self._futures.pop(job_id, None)
                self._principals.pop(job_id, None)

    def _finish(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        status: AnalysisJobStatus,
        code: str,
        message: str,
    ) -> None:
        try:
            self.store.finish_job(
                job_id,
                principal,
                status,
                error_code=code,
                error_message=message,
            )
        except AnalysisJobNotFoundError:
            LOGGER.warning("analysis_job_disappeared job_id=%s", job_id)
