from __future__ import annotations

from collections import Counter
from collections.abc import Iterable


def classify_failure(error: str) -> str:
    normalized = error.casefold()
    if normalized.startswith("status expected"):
        return "status_mismatch"
    if normalized.startswith("clarification expected"):
        return "clarification_mismatch"
    if normalized.startswith("intent "):
        field = normalized.split(" ", 2)[1]
        return f"intent_{field}_mismatch"
    if normalized.startswith("missing exact fact"):
        return "numeric_fact_mismatch"
    if "provider" in normalized or "rate limit" in normalized:
        return "provider_failure"
    if "timeout" in normalized:
        return "execution_timeout"
    return "runtime_failure"


def failure_categories(errors: Iterable[str]) -> list[str]:
    return sorted({classify_failure(error) for error in errors})


def failure_summary(categories: Iterable[str], failed_cases: int) -> dict[str, object]:
    counts = Counter(categories)
    return {
        "failed_cases": failed_cases,
        "by_category": dict(sorted(counts.items())),
    }
