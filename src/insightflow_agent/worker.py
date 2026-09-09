from __future__ import annotations

import logging
import os
import signal
from threading import Event

from insightflow_query.catalog import SemanticCatalog
from insightflow_query.executor import PostgresExecutor
from insightflow_query.service import SemanticQueryService

from .intent_resolver import build_runtime_intent_resolver
from .job_runner import AnalysisJobRunner
from .job_store_postgres import PostgresAnalysisJobStore
from .job_worker import AnalysisJobWorker
from .planner import ControlledAnalysisPlanner
from .service import ControlledAgentService
from .store import RetentionPolicy
from .store_postgres import PostgresAgentRunStore


def run() -> None:
    logging.basicConfig(
        level=os.getenv("INSIGHTFLOW_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    dsn = os.getenv("INSIGHTFLOW_DATABASE_DSN")
    if not dsn:
        raise RuntimeError("INSIGHTFLOW_DATABASE_DSN is required for insightflow-worker")

    catalog = SemanticCatalog.load()
    resolver = build_runtime_intent_resolver(catalog)
    executor = PostgresExecutor(
        dsn,
        int(os.getenv("INSIGHTFLOW_STATEMENT_TIMEOUT_MS", "5000")),
    )
    retention = RetentionPolicy(int(os.getenv("INSIGHTFLOW_AGENT_RETENTION_DAYS", "180")))
    run_store = PostgresAgentRunStore(dsn, retention)
    job_store = PostgresAnalysisJobStore(dsn)

    def analyzer() -> ControlledAgentService:
        return ControlledAgentService(
            resolver.parser,
            ControlledAnalysisPlanner(catalog),
            SemanticQueryService(catalog, executor),
            run_store,
            resolver,
        )

    runner = AnalysisJobRunner(
        analyzer,
        job_store,
        lease_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_LEASE_SECONDS", "60")),
        heartbeat_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_HEARTBEAT_SECONDS", "10")),
        max_attempts=int(os.getenv("INSIGHTFLOW_AGENT_JOB_MAX_ATTEMPTS", "3")),
        retry_base_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_RETRY_BASE_SECONDS", "1")),
    )
    worker = AnalysisJobWorker(
        runner,
        job_store,
        max_workers=int(os.getenv("INSIGHTFLOW_AGENT_JOB_WORKERS", "2")),
        poll_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_POLL_SECONDS", "0.25")),
        worker_id=os.getenv("INSIGHTFLOW_AGENT_WORKER_ID"),
    )
    stopped = Event()

    def stop(_signum: int, _frame: object) -> None:
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)
    worker.start()
    logging.getLogger("insightflow.analysis_jobs").info(
        "analysis_worker_started worker=%s concurrency=%s",
        worker.worker_id,
        worker.max_workers,
    )
    try:
        stopped.wait()
    finally:
        worker.shutdown(wait=True)
        logging.getLogger("insightflow.analysis_jobs").info(
            "analysis_worker_stopped worker=%s",
            worker.worker_id,
        )


if __name__ == "__main__":
    run()
