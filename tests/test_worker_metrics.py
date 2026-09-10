from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta
from urllib.request import urlopen
from uuid import UUID, uuid4

import pytest

from insightflow_agent.intent_resolver import ResolvedIntent
from insightflow_agent.job_store import QueueSnapshot
from insightflow_agent.models import AgentRequest, Clarification, IntentResolution
from insightflow_agent.worker_metrics import (
    ObservedIntentResolver,
    ObservedQueryExecutor,
    WorkerMetrics,
    WorkerMetricsServer,
)
from insightflow_query.errors import QueryExecutionError
from insightflow_query.executor import ExecutionResult


class StubExecutor:
    def __init__(self, *, failing: bool = False):
        self.failing = failing

    def execute(self, _plan):
        if self.failing:
            raise QueryExecutionError("database unavailable")
        return ExecutionResult([], 2.5)

    def health(self):
        return True


class FallbackResolver:
    parser = None
    requested_provider_id = "openai-responses"
    provider = object()
    unavailable_reason = None

    def resolve(self, _request, _context=None):
        return ResolvedIntent(
            value=Clarification(
                code="metric_missing",
                message="metric required",
            ),
            resolution=IntentResolution(
                requested_provider_id="openai-responses",
                selected_provider_id="rules",
                fallback=True,
                fallback_reason="provider_unavailable",
            ),
        )


def test_worker_metrics_expose_operational_counters_gauges_and_histograms():
    metrics = WorkerMetrics()
    metrics.update_queue(QueueSnapshot(queued_jobs=7, oldest_wait_seconds=12.5))
    metrics.job_finished("completed", 1.25)
    metrics.job_finished("failed", 2.5, "query_execution_failed")
    metrics.lease_renewal_failed("heartbeat")
    metrics.automatic_retry("query_execution_retry")
    metrics.provider_call("fallback", 0.5)
    metrics.database_query("success", 0.1)

    rendered = metrics.render()

    assert "insightflow_worker_queue_jobs 7" in rendered
    assert "insightflow_worker_queue_oldest_wait_seconds 12.5" in rendered
    assert 'insightflow_worker_jobs_total{outcome="completed"} 1' in rendered
    assert 'insightflow_worker_jobs_total{outcome="failed"} 1' in rendered
    assert (
        'insightflow_worker_failures_total{reason="query_execution_failed"} 1' in rendered
    )
    assert (
        'insightflow_worker_lease_renewal_failures_total{source="heartbeat"} 1' in rendered
    )
    assert 'insightflow_worker_automatic_retries_total{reason="query_execution_retry"} 1' in rendered
    assert 'insightflow_worker_job_duration_seconds_count{outcome="completed"} 1' in rendered
    assert 'insightflow_worker_provider_call_duration_seconds_count{outcome="fallback"} 1' in rendered
    assert 'insightflow_worker_database_query_duration_seconds_count{outcome="success"} 1' in rendered


def test_observed_query_executor_records_success_and_failure_without_changing_errors():
    metrics = WorkerMetrics()
    success = ObservedQueryExecutor(StubExecutor(), metrics)
    failure = ObservedQueryExecutor(StubExecutor(failing=True), metrics)

    assert success.execute(object()).elapsed_ms == 2.5
    with pytest.raises(QueryExecutionError, match="database unavailable"):
        failure.execute(object())

    rendered = metrics.render()
    assert 'insightflow_worker_database_query_duration_seconds_count{outcome="success"} 1' in rendered
    assert 'insightflow_worker_database_query_duration_seconds_count{outcome="error"} 1' in rendered


def test_observed_intent_resolver_records_provider_fallback_duration():
    metrics = WorkerMetrics()
    resolver = ObservedIntentResolver(FallbackResolver(), metrics)

    result = resolver.resolve(AgentRequest(question="2026年8月GMV是多少"))

    assert result.resolution.fallback is True
    assert (
        'insightflow_worker_provider_call_duration_seconds_count{outcome="fallback"} 1'
        in metrics.render()
    )


def test_standalone_metrics_server_exposes_prometheus_text():
    metrics = WorkerMetrics()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = WorkerMetricsServer(metrics, port=port)
    server.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2) as response:  # noqa: S310
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers["Content-Type"].startswith("text/plain")
            assert "insightflow_worker_queue_jobs 0" in body
    finally:
        server.shutdown()


def test_memory_queue_snapshot_counts_queued_jobs_and_oldest_age():
    from insightflow_agent.job_models import AnalysisJobBudget, AnalysisJobRecord
    from insightflow_agent.job_store_memory import InMemoryAnalysisJobStore
    from insightflow_agent.models import AgentRequest
    observed_at = datetime.now(UTC)
    store = InMemoryAnalysisJobStore()
    job = store.create_job(
        AnalysisJobRecord(
            job_id=uuid4(),
            tenant_id=UUID("70000000-0000-0000-0000-000000000001"),
            user_id=UUID("80000000-0000-0000-0000-000000000001"),
            request=AgentRequest(question="2026年8月GMV是多少"),
            status="queued",
            budget=AnalysisJobBudget(),
            created_at=observed_at,
            updated_at=observed_at,
            expires_at=observed_at + timedelta(days=1),
            available_at=observed_at,
        )
    )

    snapshot = store.queue_snapshot(observed_at)

    assert snapshot.queued_jobs == 1
    assert snapshot.oldest_wait_seconds == 0

    first = store.claim_next("worker-a", uuid4(), 5, observed_at)
    recovered = store.claim_next("worker-b", uuid4(), 5, observed_at + timedelta(seconds=6))
    assert first is not None
    assert recovered is not None
    assert recovered.job.job_id == job.job_id
    metrics = WorkerMetrics()
    metrics.job_claimed(recovered)
    assert "insightflow_worker_crash_recoveries_total 1" in metrics.render()
