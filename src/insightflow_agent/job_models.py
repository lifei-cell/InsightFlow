from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, computed_field

from .models import AgentRequest, StrictModel

type AnalysisJobStatus = Literal[
    "queued",
    "running",
    "cancel_requested",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
]
type AnalysisJobStepStatus = Literal["queued", "running", "completed", "skipped", "failed"]

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "timed_out"})


class AnalysisJobBudget(StrictModel):
    max_steps: int = Field(default=8, ge=1, le=8)
    timeout_seconds: float = Field(default=120, ge=1, le=900)


class AnalysisJobRequest(AgentRequest):
    budget: AnalysisJobBudget = Field(default_factory=AnalysisJobBudget)

    def agent_request(self) -> AgentRequest:
        return AgentRequest(question=self.question, as_of=self.as_of, session_id=self.session_id)


class AnalysisJobRetryRequest(StrictModel):
    budget: AnalysisJobBudget | None = None


class AnalysisJobStep(StrictModel):
    step_id: str
    operation: Literal["query", "compare", "drill_down"]
    purpose: str
    status: AnalysisJobStepStatus = "queued"
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: float | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, max_length=100)


class AnalysisJobProgress(StrictModel):
    total_steps: int = Field(ge=0, le=8)
    finished_steps: int = Field(ge=0, le=8)
    active_step_id: str | None = None
    percent: float = Field(ge=0, le=100)


class AnalysisJobBudgetUsage(StrictModel):
    steps_started: int = Field(ge=0, le=8)
    elapsed_ms: float = Field(ge=0)
    remaining_ms: float = Field(ge=0)


class AnalysisJobRecord(StrictModel):
    job_id: UUID
    tenant_id: UUID
    user_id: UUID
    request: AgentRequest
    status: AnalysisJobStatus
    budget: AnalysisJobBudget
    steps: list[AnalysisJobStep] = Field(default_factory=list, max_length=8)
    attempt: int = Field(default=1, ge=1, le=100)
    retry_of_job_id: UUID | None = None
    analysis_id: str | None = None
    cancel_requested: bool = False
    error_code: str | None = Field(default=None, max_length=100)
    error_message: str | None = Field(default=None, max_length=500)
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime
    expires_at: datetime
    available_at: datetime
    recovery_count: int = Field(default=0, ge=0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def progress(self) -> AnalysisJobProgress:
        finished = sum(step.status in {"completed", "skipped", "failed"} for step in self.steps)
        active = next((step.step_id for step in self.steps if step.status == "running"), None)
        if self.steps:
            percent = round(finished * 100 / len(self.steps), 2)
        else:
            percent = 100.0 if self.status in TERMINAL_JOB_STATUSES else 0.0
        return AnalysisJobProgress(
            total_steps=len(self.steps),
            finished_steps=finished,
            active_step_id=active,
            percent=percent,
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def budget_usage(self) -> AnalysisJobBudgetUsage:
        end = self.completed_at or datetime.now(UTC)
        elapsed_ms = (
            max((end - self.started_at).total_seconds() * 1000, 0)
            if self.started_at is not None
            else 0
        )
        budget_ms = self.budget.timeout_seconds * 1000
        return AnalysisJobBudgetUsage(
            steps_started=sum(step.started_at is not None for step in self.steps),
            elapsed_ms=round(elapsed_ms, 3),
            remaining_ms=round(max(budget_ms - elapsed_ms, 0), 3),
        )
