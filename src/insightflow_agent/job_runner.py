from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Protocol
from uuid import UUID

from insightflow_query.errors import QueryExecutionError, SemanticQueryError

from .execution import (
    AnalysisBudgetExceededError,
    AnalysisCancelledError,
    AnalysisExecutionControl,
    AnalysisExecutionObserver,
)
from .job_models import AnalysisJobStatus, AnalysisJobStepStatus
from .job_store import (
    AnalysisJobLeaseLostError,
    AnalysisJobNotFoundError,
    AnalysisJobStore,
    ClaimedAnalysisJob,
)
from .models import AgentRequest, AgentResponse, AnalysisStep
from .security import AuthPrincipal
from .store import SessionAccessDeniedError
from .worker_metrics import WorkerMetrics

LOGGER = logging.getLogger("insightflow.analysis_jobs")


class AgentAnalyzer(Protocol):
    def analyze(
        self,
        request: AgentRequest,
        principal: AuthPrincipal,
        execution_control: AnalysisExecutionControl | None = None,
        source_job_id: UUID | None = None,
    ) -> AgentResponse: ...


class _JobObserver(AnalysisExecutionObserver):
    def __init__(
        self,
        store: AnalysisJobStore,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
    ):
        self._store = store
        self._job_id = job_id
        self._principal = principal
        self._lease_token = lease_token

    def plan_created(self, steps: list[AnalysisStep]) -> None:
        self._store.set_plan(self._job_id, self._principal, self._lease_token, steps)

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
            self._lease_token,
            step.step_id,
            status,
            occurred_at=datetime.now(UTC),
            duration_ms=duration_ms,
            error_code=error_code,
        )


class AnalysisJobRunner:
    def __init__(
        self,
        analyzer_factory: Callable[[], AgentAnalyzer],
        store: AnalysisJobStore,
        *,
        lease_seconds: float = 60,
        heartbeat_seconds: float = 10,
        max_attempts: int = 3,
        retry_base_seconds: float = 1,
        metrics: WorkerMetrics | None = None,
    ):
        if heartbeat_seconds <= 0 or heartbeat_seconds >= lease_seconds:
            raise ValueError("heartbeat seconds must be positive and shorter than the lease")
        if not 1 <= max_attempts <= 10:
            raise ValueError("automatic retry attempts must be between 1 and 10")
        if not 0 <= retry_base_seconds <= 300:
            raise ValueError("retry base seconds must be between 0 and 300")
        self._analyzer_factory = analyzer_factory
        self.store = store
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_attempts = max_attempts
        self.retry_base_seconds = retry_base_seconds
        self.metrics = metrics or WorkerMetrics()

    def run(self, claim: ClaimedAnalysisJob) -> None:
        started = time.perf_counter()
        job = claim.job
        principal = AuthPrincipal(tenant_id=job.tenant_id, user_id=job.user_id)
        LOGGER.info(
            "analysis_job_started job_id=%s worker=%s attempt=%s recovery_count=%s",
            job.job_id,
            claim.lease_owner,
            job.attempt,
            job.recovery_count,
        )
        heartbeat_stop = Event()
        lease_lost = Event()
        heartbeat = Thread(
            target=self._heartbeat,
            args=(job.job_id, claim.lease_token, heartbeat_stop, lease_lost),
            name=f"analysis-heartbeat-{job.job_id}",
            daemon=True,
        )
        heartbeat.start()
        try:
            if job.cancel_requested:
                self._finish(
                    claim,
                    principal,
                    "cancelled",
                    "analysis_cancelled",
                    "analysis job was cancelled",
                    started,
                )
                return
            observer = _JobObserver(self.store, job.job_id, principal, claim.lease_token)
            control = AnalysisExecutionControl(
                max_steps=job.budget.max_steps,
                timeout_seconds=job.budget.timeout_seconds,
                cancel_requested=lambda: self._cancelled_or_fenced(
                    job.job_id,
                    principal,
                    claim.lease_token,
                    lease_lost,
                ),
                observer=observer,
            )
            response = self._analyzer_factory().analyze(
                job.request,
                principal,
                control,
                source_job_id=job.job_id,
            )
            if lease_lost.is_set():
                raise AnalysisJobLeaseLostError(str(job.job_id))
            if not self.store.renew_lease(job.job_id, claim.lease_token, self.lease_seconds):
                self.metrics.lease_renewal_failed("completion")
                raise AnalysisJobLeaseLostError(str(job.job_id))
            self.store.finish_job(
                job.job_id,
                principal,
                claim.lease_token,
                "completed",
                analysis_id=response.analysis_id,
            )
            LOGGER.info(
                "analysis_job_completed job_id=%s worker=%s analysis_id=%s",
                job.job_id,
                claim.lease_owner,
                response.analysis_id,
            )
            self.metrics.job_finished("completed", time.perf_counter() - started)
        except AnalysisCancelledError:
            if not lease_lost.is_set():
                self._finish(
                    claim,
                    principal,
                    "cancelled",
                    "analysis_cancelled",
                    "analysis job was cancelled",
                    started,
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
            self._finish(claim, principal, status, exc.code, message, started)
        except SessionAccessDeniedError:
            self._finish(
                claim,
                principal,
                "failed",
                "session_not_found",
                "agent session was not found",
                started,
            )
        except SemanticQueryError:
            self._finish(
                claim,
                principal,
                "failed",
                "invalid_analysis_request",
                "analysis request was rejected by semantic controls",
                started,
            )
        except QueryExecutionError as exc:
            if job.attempt < self.max_attempts and _is_retryable_query_error(exc):
                delay = self.retry_base_seconds * (2 ** (job.attempt - 1))
                self.store.requeue_job(
                    job.job_id,
                    principal,
                    claim.lease_token,
                    datetime.now(UTC) + timedelta(seconds=delay),
                    error_code="query_execution_retry",
                    error_message="a transient controlled query step failed",
                )
                self.metrics.automatic_retry("query_execution_retry")
                LOGGER.warning(
                    "analysis_job_requeued job_id=%s worker=%s attempt=%s delay_seconds=%s",
                    job.job_id,
                    claim.lease_owner,
                    job.attempt + 1,
                    delay,
                )
            else:
                self._finish(
                    claim,
                    principal,
                    "failed",
                    "query_execution_failed",
                    "a controlled query step failed",
                    started,
                )
        except AnalysisJobLeaseLostError:
            LOGGER.warning(
                "analysis_job_lease_lost job_id=%s worker=%s",
                job.job_id,
                claim.lease_owner,
            )
        except Exception:
            LOGGER.exception("analysis_job_failed job_id=%s", job.job_id)
            self._finish(
                claim,
                principal,
                "failed",
                "analysis_failed",
                "analysis job failed",
                started,
            )
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=self.heartbeat_seconds + 1)

    def _heartbeat(
        self,
        job_id: UUID,
        lease_token: UUID,
        stopped: Event,
        lease_lost: Event,
    ) -> None:
        while not stopped.wait(self.heartbeat_seconds):
            try:
                if not self.store.renew_lease(job_id, lease_token, self.lease_seconds):
                    self.metrics.lease_renewal_failed("heartbeat")
                    lease_lost.set()
                    return
            except Exception:
                self.metrics.lease_renewal_failed("heartbeat")
                LOGGER.exception("analysis_job_heartbeat_failed job_id=%s", job_id)

    def _cancelled_or_fenced(
        self,
        job_id: UUID,
        principal: AuthPrincipal,
        lease_token: UUID,
        lease_lost: Event,
    ) -> bool:
        if lease_lost.is_set():
            return True
        if not self.store.renew_lease(job_id, lease_token, self.lease_seconds):
            self.metrics.lease_renewal_failed("checkpoint")
            lease_lost.set()
            return True
        return self.store.cancellation_requested(job_id, principal)

    def _finish(
        self,
        claim: ClaimedAnalysisJob,
        principal: AuthPrincipal,
        status: AnalysisJobStatus,
        code: str,
        message: str,
        started: float,
    ) -> None:
        try:
            self.store.finish_job(
                claim.job.job_id,
                principal,
                claim.lease_token,
                status,
                error_code=code,
                error_message=message,
            )
            LOGGER.info(
                "analysis_job_finished job_id=%s worker=%s status=%s error_code=%s",
                claim.job.job_id,
                claim.lease_owner,
                status,
                code,
            )
            self.metrics.job_finished(status, time.perf_counter() - started, code)
        except (AnalysisJobLeaseLostError, AnalysisJobNotFoundError):
            LOGGER.warning("analysis_job_finish_fenced job_id=%s", claim.job.job_id)


def _is_retryable_query_error(exc: QueryExecutionError) -> bool:
    message = str(exc).lower()
    return any(
        marker in message
        for marker in (
            "postgresql query failed",
            "connection",
            "timeout",
            "temporarily unavailable",
            "server closed",
        )
    )
