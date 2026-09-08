from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

CORE_INTENTS = ("query", "compare", "root_cause")
REQUIRED_COHORTS = ("adversarial", "multi_turn")
type CoreIntent = Literal["query", "compare", "root_cause"]


@dataclass
class AccuracyCounter:
    correct: int = 0
    total: int = 0

    def add(self, correct: bool, amount: int = 1) -> None:
        self.total += amount
        self.correct += amount if correct else 0

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    def report(self) -> dict[str, int | float]:
        return {
            "correct": self.correct,
            "total": self.total,
            "accuracy": round(self.accuracy, 6),
        }


@dataclass
class SuiteScorecard:
    intent: AccuracyCounter = field(default_factory=AccuracyCounter)
    facts: AccuracyCounter = field(default_factory=AccuracyCounter)
    clarification_recall: AccuracyCounter = field(default_factory=AccuracyCounter)
    clarification_code: AccuracyCounter = field(default_factory=AccuracyCounter)
    by_intent: dict[str, AccuracyCounter] = field(
        default_factory=lambda: {kind: AccuracyCounter() for kind in CORE_INTENTS}
    )
    by_cohort: dict[str, dict[str, AccuracyCounter]] = field(
        default_factory=lambda: {
            cohort: {kind: AccuracyCounter() for kind in CORE_INTENTS}
            for cohort in REQUIRED_COHORTS
        }
    )

    def observe(
        self,
        case: dict[str, Any],
        *,
        intent_correct: bool,
        fact_correct: int,
        fact_total: int,
        actual_status: str | None,
        clarification_code_correct: bool,
    ) -> None:
        self.intent.add(intent_correct)
        self.facts.total += fact_total
        self.facts.correct += fact_correct
        expected = case["expected"]
        if expected["status"] == "needs_clarification":
            self.clarification_recall.add(actual_status == "needs_clarification")
            self.clarification_code.add(clarification_code_correct)
            return
        kind = expected["intent"]["kind"]
        self.by_intent[kind].add(intent_correct)
        for cohort in set(case.get("tags", [])) & set(REQUIRED_COHORTS):
            self.by_cohort[cohort][kind].add(intent_correct)

    def report(self) -> dict[str, Any]:
        return {
            "intent_accuracy": self.intent.report(),
            "numeric_fact_consistency": self.facts.report(),
            "core_intents": {
                kind: self.by_intent[kind].report() for kind in CORE_INTENTS
            },
            "clarification": {
                "recall": self.clarification_recall.report(),
                "code_accuracy": self.clarification_code.report(),
            },
            "cohorts": {
                cohort: {
                    "core_intents": {
                        kind: self.by_cohort[cohort][kind].report()
                        for kind in CORE_INTENTS
                    }
                }
                for cohort in REQUIRED_COHORTS
            },
        }


def suite_quality_passes(
    report: dict[str, Any],
    *,
    intent_threshold: float,
    fact_threshold: float,
    clarification_threshold: float,
    minimum_cases: int,
    require_all_segments: bool,
) -> dict[str, bool]:
    metrics = report["quality"]

    def counters_pass(counters: dict[str, dict[str, Any]]) -> bool:
        return all(
            (not require_all_segments or item["total"] > 0)
            and (item["total"] == 0 or item["accuracy"] >= intent_threshold)
            for item in counters.values()
        )

    return {
        "minimum_suite_size": report["cases"] >= minimum_cases,
        "intent_accuracy": metrics["intent_accuracy"]["accuracy"] >= intent_threshold,
        "core_intent_accuracy": counters_pass(metrics["core_intents"]),
        "adversarial_core_intent_accuracy": counters_pass(
            metrics["cohorts"]["adversarial"]["core_intents"]
        ),
        "multi_turn_core_intent_accuracy": counters_pass(
            metrics["cohorts"]["multi_turn"]["core_intents"]
        ),
        "clarification_recall": (
            (
                not require_all_segments
                and metrics["clarification"]["recall"]["total"] == 0
            )
            or metrics["clarification"]["recall"]["accuracy"] >= clarification_threshold
        ),
        "numeric_fact_consistency": (
            (
                not require_all_segments
                and metrics["numeric_fact_consistency"]["total"] == 0
            )
            or metrics["numeric_fact_consistency"]["accuracy"] >= fact_threshold
        ),
    }
