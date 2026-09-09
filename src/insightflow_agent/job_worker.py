from __future__ import annotations

import logging
import os
import socket
import time
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Lock, Thread
from uuid import uuid4

from .job_runner import AnalysisJobRunner
from .job_store import AnalysisJobStore

LOGGER = logging.getLogger("insightflow.analysis_jobs")


class AnalysisJobWorker:
    def __init__(
        self,
        runner: AnalysisJobRunner,
        store: AnalysisJobStore,
        *,
        max_workers: int = 2,
        poll_seconds: float = 0.25,
        worker_id: str | None = None,
        cleanup_interval_seconds: float = 300,
    ):
        if not 1 <= max_workers <= 16:
            raise ValueError("analysis job workers must be between 1 and 16")
        if poll_seconds <= 0:
            raise ValueError("poll seconds must be positive")
        self.runner = runner
        self.store = store
        self.max_workers = max_workers
        self.poll_seconds = poll_seconds
        self.worker_id = worker_id or _worker_id()
        self.cleanup_interval_seconds = cleanup_interval_seconds
        self._stop = Event()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="insightflow-analysis",
        )
        self._futures: set[Future[None]] = set()
        self._lock = Lock()
        self._thread: Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = Thread(
                target=self._run_loop,
                name=f"analysis-worker-{self.worker_id}",
                daemon=True,
            )
            self._thread.start()

    def shutdown(self, wait: bool = True) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(self.poll_seconds * 2, 1))
        self._executor.shutdown(wait=wait, cancel_futures=False)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run_loop(self) -> None:
        next_cleanup = time.monotonic() + self.cleanup_interval_seconds
        while not self._stop.is_set():
            with self._lock:
                completed = {future for future in self._futures if future.done()}
                self._futures.difference_update(completed)
                capacity = self.max_workers - len(self._futures)
            claimed = False
            for _ in range(capacity):
                try:
                    claim = self.store.claim_next(
                        self.worker_id,
                        uuid4(),
                        self.runner.lease_seconds,
                    )
                except Exception:
                    LOGGER.exception("analysis_job_claim_failed worker=%s", self.worker_id)
                    break
                if claim is None:
                    break
                claimed = True
                LOGGER.info(
                    "analysis_job_claimed job_id=%s worker=%s recovery_count=%s",
                    claim.job.job_id,
                    self.worker_id,
                    claim.job.recovery_count,
                )
                future = self._executor.submit(self.runner.run, claim)
                with self._lock:
                    self._futures.add(future)
            if time.monotonic() >= next_cleanup:
                try:
                    self.store.purge_expired()
                except Exception:
                    LOGGER.exception("analysis_job_cleanup_failed worker=%s", self.worker_id)
                next_cleanup = time.monotonic() + self.cleanup_interval_seconds
            if not claimed:
                self._stop.wait(self.poll_seconds)


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"
