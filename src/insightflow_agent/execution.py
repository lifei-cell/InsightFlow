from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .models import AnalysisStep


class AnalysisCancelledError(RuntimeError):
    """Raised at a safe checkpoint after an asynchronous cancellation request."""


class AnalysisBudgetExceededError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class AnalysisExecutionObserver(Protocol):
    def plan_created(self, steps: list[AnalysisStep]) -> None: ...

    def step_started(self, step: AnalysisStep) -> None: ...

    def step_completed(self, step: AnalysisStep, duration_ms: float) -> None: ...

    def step_failed(self, step: AnalysisStep, code: str, duration_ms: float) -> None: ...

    def step_skipped(self, step: AnalysisStep, code: str) -> None: ...


@dataclass
class AnalysisExecutionControl:
    max_steps: int
    timeout_seconds: float
    cancel_requested: Callable[[], bool]
    observer: AnalysisExecutionObserver
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self._started_at = self.clock()

    def register_plan(self, steps: list[AnalysisStep]) -> None:
        self.checkpoint()
        self.observer.plan_created(steps)
        if len(steps) > self.max_steps:
            raise AnalysisBudgetExceededError("step_budget_exceeded")

    def before_step(self, step: AnalysisStep) -> float:
        self.checkpoint()
        self.observer.step_started(step)
        return self.clock()

    def after_step(self, step: AnalysisStep, started_at: float) -> None:
        self.observer.step_completed(step, max((self.clock() - started_at) * 1000, 0))
        self.checkpoint()

    def failed_step(self, step: AnalysisStep, started_at: float) -> None:
        self.observer.step_failed(
            step,
            "step_execution_failed",
            max((self.clock() - started_at) * 1000, 0),
        )

    def skip_step(self, step: AnalysisStep, code: str) -> None:
        self.observer.step_skipped(step, code)

    def checkpoint(self) -> None:
        if self.cancel_requested():
            raise AnalysisCancelledError("analysis_cancelled")
        if self.clock() - self._started_at >= self.timeout_seconds:
            raise AnalysisBudgetExceededError("total_time_budget_exceeded")
