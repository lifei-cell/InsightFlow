from __future__ import annotations

import time
from decimal import Decimal
from threading import Event
from uuid import UUID

from insightflow_agent.job_models import AnalysisJobBudget
from insightflow_agent.job_service import AnalysisJobManager
from insightflow_agent.job_store_memory import InMemoryAnalysisJobStore
from insightflow_agent.models import AgentRequest
from insightflow_agent.parser import NaturalLanguageIntentParser
from insightflow_agent.planner import ControlledAnalysisPlanner
from insightflow_agent.security import AuthPrincipal
from insightflow_agent.service import ControlledAgentService
from insightflow_agent.store import RetentionPolicy
from insightflow_agent.store_memory import InMemoryAgentRunStore
from insightflow_query.catalog import SemanticCatalog
from insightflow_query.errors import QueryExecutionError
from insightflow_query.executor import ExecutionResult
from insightflow_query.service import SemanticQueryService

PRINCIPAL = AuthPrincipal(
    tenant_id=UUID("70000000-0000-0000-0000-000000000001"),
    user_id=UUID("80000000-0000-0000-0000-000000000001"),
)
FOREIGN_PRINCIPAL = AuthPrincipal(
    tenant_id=UUID("70000000-0000-0000-0000-000000000002"),
    user_id=UUID("80000000-0000-0000-0000-000000000002"),
)


class JobExecutor:
    def __init__(self) -> None:
        self.calls = 0
        self.started = Event()
        self.release = Event()
        self.block = False
        self.fail = False
        self.delay_seconds = 0.0

    def execute(self, plan):
        self.calls += 1
        self.started.set()
        if self.block:
            self.release.wait(timeout=3)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        if self.fail:
            raise QueryExecutionError("controlled failure")
        values = {"region": "华东", "category": "美妆", "channel": "Douyin"}
        comparison = {
            "baseline_value": Decimal("120"),
            "current_value": Decimal("100"),
            "change": Decimal("-20"),
            "absolute_change": Decimal("20"),
            "change_rate": Decimal("-0.1667"),
        }
        row = {
            field: values.get(field, comparison.get(field, Decimal("100")))
            for field in plan.output_fields
        }
        return ExecutionResult([row], 1.0)

    def health(self):
        return True


def build_manager(executor: JobExecutor | None = None):
    catalog = SemanticCatalog.load()
    query_executor = executor or JobExecutor()
    run_store = InMemoryAgentRunStore()
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog),
        ControlledAnalysisPlanner(catalog),
        SemanticQueryService(catalog, query_executor),
        run_store,
    )
    job_store = InMemoryAnalysisJobStore()
    manager = AnalysisJobManager(lambda: agent, job_store, RetentionPolicy(), max_workers=1)
    return manager, job_store, run_store, query_executor


def wait_for_status(manager, job_id, statuses, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get(job_id, PRINCIPAL)
        if job is not None and job.status in statuses:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job did not reach {statuses}")


def test_async_root_cause_job_records_step_progress_and_result():
    manager, _, run_store, _ = build_manager()
    try:
        accepted = manager.submit(
            AgentRequest(question="2026年8月毛利为什么下降"),
            AnalysisJobBudget(),
            PRINCIPAL,
        )

        completed = wait_for_status(manager, accepted.job_id, {"completed"})

        assert completed.analysis_id is not None
        assert [step.status for step in completed.steps] == ["completed"] * 6
        assert completed.progress.percent == 100
        assert completed.budget_usage.steps_started == 6
        assert run_store.get_run(completed.analysis_id, PRINCIPAL) is not None
        assert manager.get(accepted.job_id, FOREIGN_PRINCIPAL) is None
    finally:
        manager.shutdown()


def test_running_job_can_be_cancelled_at_a_safe_step_checkpoint():
    executor = JobExecutor()
    executor.block = True
    manager, _, _, _ = build_manager(executor)
    try:
        accepted = manager.submit(
            AgentRequest(question="2026年8月毛利为什么下降"),
            AnalysisJobBudget(),
            PRINCIPAL,
        )
        assert executor.started.wait(timeout=2)

        cancelling = manager.cancel(accepted.job_id, PRINCIPAL)
        assert cancelling.status == "cancel_requested"
        executor.release.set()
        cancelled = wait_for_status(manager, accepted.job_id, {"cancelled"})

        assert cancelled.cancel_requested is True
        assert cancelled.analysis_id is None
        assert cancelled.error_code == "analysis_cancelled"
        assert cancelled.steps[0].status == "completed"
        assert all(step.status == "skipped" for step in cancelled.steps[1:])
    finally:
        executor.release.set()
        manager.shutdown()


def test_failed_job_can_be_retried_with_a_new_attempt():
    executor = JobExecutor()
    executor.fail = True
    manager, _, _, _ = build_manager(executor)
    try:
        first = manager.submit(
            AgentRequest(question="2026年8月毛利为什么下降"),
            AnalysisJobBudget(),
            PRINCIPAL,
        )
        failed = wait_for_status(manager, first.job_id, {"failed"})
        assert failed.error_code == "query_execution_failed"
        assert failed.steps[0].status == "failed"

        executor.fail = False
        retried = manager.retry(first.job_id, PRINCIPAL)
        completed = wait_for_status(manager, retried.job_id, {"completed"})

        assert completed.retry_of_job_id == first.job_id
        assert completed.attempt == 2
        assert completed.analysis_id is not None
    finally:
        manager.shutdown()


def test_plan_is_rejected_before_execution_when_step_budget_is_exceeded():
    manager, _, _, executor = build_manager()
    try:
        accepted = manager.submit(
            AgentRequest(question="2026年8月毛利为什么下降"),
            AnalysisJobBudget(max_steps=2),
            PRINCIPAL,
        )

        failed = wait_for_status(manager, accepted.job_id, {"failed"})

        assert failed.error_code == "step_budget_exceeded"
        assert len(failed.steps) == 6
        assert all(step.status == "skipped" for step in failed.steps)
        assert executor.calls == 0
    finally:
        manager.shutdown()


def test_total_time_budget_marks_job_timed_out_after_the_active_step():
    executor = JobExecutor()
    executor.delay_seconds = 1.05
    manager, _, _, _ = build_manager(executor)
    try:
        accepted = manager.submit(
            AgentRequest(question="2026年8月GMV是多少"),
            AnalysisJobBudget(timeout_seconds=1),
            PRINCIPAL,
        )

        timed_out = wait_for_status(manager, accepted.job_id, {"timed_out"})

        assert timed_out.error_code == "total_time_budget_exceeded"
        assert timed_out.analysis_id is None
        assert timed_out.steps[0].status == "completed"
        assert timed_out.budget_usage.remaining_ms == 0
    finally:
        manager.shutdown()


def test_queued_job_can_be_cancelled_before_a_worker_claims_it():
    executor = JobExecutor()
    executor.block = True
    manager, _, _, _ = build_manager(executor)
    try:
        active = manager.submit(
            AgentRequest(question="2026年8月GMV是多少"),
            AnalysisJobBudget(),
            PRINCIPAL,
        )
        assert executor.started.wait(timeout=2)
        queued = manager.submit(
            AgentRequest(question="2026年7月GMV是多少"),
            AnalysisJobBudget(),
            PRINCIPAL,
        )
        assert queued.budget_usage.elapsed_ms == 0

        cancelled = manager.cancel(queued.job_id, PRINCIPAL)

        assert cancelled.status == "cancelled"
        assert cancelled.error_code == "analysis_cancelled"
        executor.release.set()
        wait_for_status(manager, active.job_id, {"completed"})
    finally:
        executor.release.set()
        manager.shutdown()
