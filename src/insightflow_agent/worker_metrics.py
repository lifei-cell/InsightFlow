from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import Any

from insightflow_query.compiler import QueryPlan
from insightflow_query.executor import ExecutionResult, QueryExecutor

from .intent_resolver import IntentResolver, ResolvedIntent
from .job_store import ClaimedAnalysisJob, QueueSnapshot
from .models import AgentRequest, AnalysisIntent

_DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900)


class _Histogram:
    def __init__(self, buckets: tuple[float, ...] = _DURATION_BUCKETS):
        self.buckets = buckets
        self.counts = [0] * len(buckets)
        self.count = 0
        self.total = 0.0

    def observe(self, value: float) -> None:
        value = max(float(value), 0.0)
        self.count += 1
        self.total += value
        for index, upper_bound in enumerate(self.buckets):
            if value <= upper_bound:
                self.counts[index] += 1


class WorkerMetrics:
    """Thread-safe, low-cardinality Worker metrics in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._queue_jobs = 0
        self._queue_oldest_wait_seconds = 0.0
        self._jobs: dict[str, int] = defaultdict(int)
        self._failures: dict[str, int] = defaultdict(int)
        self._lease_failures: dict[str, int] = defaultdict(int)
        self._recoveries = 0
        self._retries: dict[str, int] = defaultdict(int)
        self._job_duration: dict[str, _Histogram] = defaultdict(_Histogram)
        self._queue_duration = _Histogram()
        self._provider_duration: dict[str, _Histogram] = defaultdict(_Histogram)
        self._database_duration: dict[str, _Histogram] = defaultdict(_Histogram)

    def update_queue(self, snapshot: QueueSnapshot) -> None:
        with self._lock:
            self._queue_jobs = snapshot.queued_jobs
            self._queue_oldest_wait_seconds = snapshot.oldest_wait_seconds

    def job_claimed(self, claim: ClaimedAnalysisJob) -> None:
        started_at = claim.job.started_at or claim.job.updated_at
        queue_seconds = max((started_at - claim.job.available_at).total_seconds(), 0.0)
        with self._lock:
            self._queue_duration.observe(queue_seconds)
            if claim.recovered:
                self._recoveries += 1

    def job_finished(self, outcome: str, duration_seconds: float, reason: str | None = None) -> None:
        with self._lock:
            self._jobs[outcome] += 1
            self._job_duration[outcome].observe(duration_seconds)
            if outcome in {"failed", "timed_out"}:
                self._failures[_bounded_reason(reason)] += 1

    def lease_renewal_failed(self, source: str) -> None:
        with self._lock:
            self._lease_failures[source] += 1

    def automatic_retry(self, reason: str) -> None:
        with self._lock:
            self._retries[_bounded_reason(reason)] += 1

    def provider_call(self, outcome: str, duration_seconds: float) -> None:
        with self._lock:
            self._provider_duration[outcome].observe(duration_seconds)

    def database_query(self, outcome: str, duration_seconds: float) -> None:
        with self._lock:
            self._database_duration[outcome].observe(duration_seconds)

    def render(self) -> str:
        with self._lock:
            lines = [
                "# HELP insightflow_worker_queue_jobs Number of queued analysis jobs.",
                "# TYPE insightflow_worker_queue_jobs gauge",
                f"insightflow_worker_queue_jobs {self._queue_jobs}",
                "# HELP insightflow_worker_queue_oldest_wait_seconds Age of the oldest queued job.",
                "# TYPE insightflow_worker_queue_oldest_wait_seconds gauge",
                f"insightflow_worker_queue_oldest_wait_seconds {_number(self._queue_oldest_wait_seconds)}",
            ]
            _counter(
                lines,
                "insightflow_worker_jobs_total",
                "Terminal analysis jobs by outcome.",
                "outcome",
                self._jobs,
                defaults=("completed", "failed", "cancelled", "timed_out"),
            )
            _counter(
                lines,
                "insightflow_worker_failures_total",
                "Terminal Worker failures by bounded reason.",
                "reason",
                self._failures,
            )
            _counter(
                lines,
                "insightflow_worker_lease_renewal_failures_total",
                "Lease renewal failures by call site.",
                "source",
                self._lease_failures,
                defaults=("heartbeat", "checkpoint", "completion"),
            )
            lines.extend(
                (
                    "# HELP insightflow_worker_crash_recoveries_total Jobs reclaimed after an expired lease.",
                    "# TYPE insightflow_worker_crash_recoveries_total counter",
                    f"insightflow_worker_crash_recoveries_total {self._recoveries}",
                )
            )
            _counter(
                lines,
                "insightflow_worker_automatic_retries_total",
                "Automatic retries by bounded failure reason.",
                "reason",
                self._retries,
            )
            _histograms(
                lines,
                "insightflow_worker_job_duration_seconds",
                "End-to-end Worker execution duration by terminal outcome.",
                "outcome",
                self._job_duration,
            )
            _histograms(
                lines,
                "insightflow_worker_queue_duration_seconds",
                "Ready-to-claim queue duration for each execution attempt.",
                None,
                {"": self._queue_duration},
            )
            _histograms(
                lines,
                "insightflow_worker_provider_call_duration_seconds",
                "Intent Provider resolution duration by outcome.",
                "outcome",
                self._provider_duration,
            )
            _histograms(
                lines,
                "insightflow_worker_database_query_duration_seconds",
                "Controlled database query duration by outcome.",
                "outcome",
                self._database_duration,
            )
            return "\n".join(lines) + "\n"


class ObservedIntentResolver:
    def __init__(self, delegate: IntentResolver, metrics: WorkerMetrics):
        self._delegate = delegate
        self._metrics = metrics
        self.parser = delegate.parser
        self.requested_provider_id = delegate.requested_provider_id
        self.provider = delegate.provider
        self.unavailable_reason = delegate.unavailable_reason

    def resolve(
        self,
        request: AgentRequest,
        context: AnalysisIntent | None = None,
    ) -> ResolvedIntent:
        started = time.perf_counter()
        try:
            result = self._delegate.resolve(request, context)
        except Exception:
            if self.provider is not None:
                self._metrics.provider_call("error", time.perf_counter() - started)
            raise
        if self.provider is not None and result.resolution.requested_provider_id != "rules":
            outcome = "fallback" if result.resolution.selected_provider_id == "rules" else "success"
            self._metrics.provider_call(outcome, time.perf_counter() - started)
        return result


class ObservedQueryExecutor:
    def __init__(self, delegate: QueryExecutor, metrics: WorkerMetrics):
        self._delegate = delegate
        self._metrics = metrics

    def execute(self, plan: QueryPlan) -> ExecutionResult:
        started = time.perf_counter()
        try:
            result = self._delegate.execute(plan)
        except Exception:
            self._metrics.database_query("error", time.perf_counter() - started)
            raise
        self._metrics.database_query("success", time.perf_counter() - started)
        return result

    def health(self) -> bool:
        return self._delegate.health()


class WorkerMetricsServer:
    def __init__(
        self,
        metrics: WorkerMetrics,
        host: str = "127.0.0.1",
        port: int = 9464,
        server_factory: Callable[..., ThreadingHTTPServer] = ThreadingHTTPServer,
    ):
        if not 0 <= port <= 65535:
            raise ValueError("metrics port must be between 0 and 65535")
        self._metrics = metrics
        self._host = host
        self._port = port
        self._server_factory = server_factory
        self._server: ThreadingHTTPServer | None = None
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._port == 0 or self._server is not None:
            return
        metrics = self._metrics

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path != "/metrics":
                    self.send_error(404)
                    return
                body = metrics.render().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *args: Any) -> None:
                return

        self._server = self._server_factory((self._host, self._port), Handler)
        self._thread = Thread(target=self._server.serve_forever, name="worker-metrics", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._server = None
        self._thread = None


def _bounded_reason(reason: str | None) -> str:
    if not reason:
        return "unknown"
    normalized = "".join(
        character if character.isalnum() or character == "_" else "_" for character in reason
    )
    return normalized[:100] or "unknown"


def _counter(
    lines: list[str],
    name: str,
    help_text: str,
    label: str,
    values: dict[str, int],
    defaults: tuple[str, ...] = (),
) -> None:
    lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} counter"))
    for key in sorted(set(values) | set(defaults)):
        lines.append(f'{name}{{{label}="{_escape(key)}"}} {values.get(key, 0)}')


def _histograms(
    lines: list[str],
    name: str,
    help_text: str,
    label: str | None,
    values: dict[str, _Histogram],
) -> None:
    lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} histogram"))
    for key in sorted(values):
        histogram = values[key]
        base_labels = f'{label}="{_escape(key)}",' if label is not None else ""
        suffix_labels = f'{{{label}="{_escape(key)}"}}' if label is not None else ""
        for upper_bound, count in zip(histogram.buckets, histogram.counts, strict=True):
            lines.append(
                f'{name}_bucket{{{base_labels}le="{_number(upper_bound)}"}} {count}'
            )
        lines.append(f'{name}_bucket{{{base_labels}le="+Inf"}} {histogram.count}')
        lines.append(f"{name}_sum{suffix_labels} {_number(histogram.total)}")
        lines.append(f"{name}_count{suffix_labels} {histogram.count}")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    return format(value, ".12g")
