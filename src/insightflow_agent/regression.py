from __future__ import annotations

from typing import Any

VERSION_COMPONENTS = {
    "model_id": "model",
    "model_version": "model",
    "prompt_id": "prompt",
    "prompt_version": "prompt",
    "prompt_hash": "prompt",
    "catalog_version": "catalog",
    "catalog_hash": "catalog",
    "parser_version": "parser",
    "planner_version": "planner",
    "answer_version": "answer",
}


class RegressionReportError(ValueError):
    pass


def compare_evaluations(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    maximum_metric_drop: float = 0.0,
) -> dict[str, Any]:
    if maximum_metric_drop < 0 or maximum_metric_drop > 1:
        raise RegressionReportError("maximum_metric_drop must be between 0 and 1")
    baseline_versions = _mapping(baseline, "versions")
    candidate_versions = _mapping(candidate, "versions")
    version_changes: list[dict[str, Any]] = []
    changed_components: set[str] = set()
    for field, component in VERSION_COMPONENTS.items():
        before = baseline_versions.get(field)
        after = candidate_versions.get(field)
        if before != after:
            version_changes.append({"field": field, "baseline": before, "candidate": after})
            changed_components.add(component)

    baseline_metrics = _mapping(baseline, "metrics")
    candidate_metrics = _mapping(candidate, "metrics")
    metric_deltas: dict[str, float] = {}
    regressions: list[str] = []
    improvements: list[str] = []
    for metric in ("intent_accuracy", "numeric_fact_consistency"):
        before = float(baseline_metrics.get(metric, 0.0))
        after = float(candidate_metrics.get(metric, 0.0))
        delta = round(after - before, 6)
        metric_deltas[metric] = delta
        if delta < -maximum_metric_drop:
            regressions.append(f"{metric} decreased by {abs(delta):.6f}")
        elif delta > 0:
            improvements.append(f"{metric} increased by {delta:.6f}")

    segment_deltas = _segment_deltas(baseline, candidate)
    for metric, delta in segment_deltas.items():
        if delta < -maximum_metric_drop:
            regressions.append(f"{metric} decreased by {abs(delta):.6f}")
        elif delta > 0:
            improvements.append(f"{metric} increased by {delta:.6f}")

    failure_delta = _failure_delta(baseline, candidate)
    if any(value > 0 for value in failure_delta.values()):
        regressions.append("one or more failure categories increased")
    candidate_failed_gates = sorted(
        gate for gate, passed in _mapping(candidate, "gates").items() if passed is not True
    )
    if candidate.get("passed") is not True:
        regressions.append("candidate quality gates did not pass")

    verdict = "promote" if not regressions else "hold"
    if changed_components:
        subject = ", ".join(sorted(changed_components))
        conclusion = (
            f"{subject} changed; regression evaluation passed and the candidate can advance."
            if verdict == "promote"
            else f"{subject} changed; regression evaluation found blocking degradation."
        )
    else:
        conclusion = (
            "No runtime component fingerprint changed; current quality gates remain green."
            if verdict == "promote"
            else "No runtime component fingerprint changed, but the candidate regressed."
        )
    return {
        "regression_version": 1,
        "verdict": verdict,
        "conclusion": conclusion,
        "changed_components": sorted(changed_components),
        "version_changes": version_changes,
        "metric_deltas": metric_deltas,
        "segment_deltas": segment_deltas,
        "failure_category_delta": failure_delta,
        "failed_gates": candidate_failed_gates,
        "regressions": regressions,
        "improvements": improvements,
    }


def _mapping(report: dict[str, Any], key: str) -> dict[str, Any]:
    value = report.get(key)
    if not isinstance(value, dict):
        raise RegressionReportError(f"evaluation report is missing {key}")
    return value


def _failure_delta(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, int]:
    baseline_counts = _aggregate_failures(baseline)
    candidate_counts = _aggregate_failures(candidate)
    return {
        category: candidate_counts.get(category, 0) - baseline_counts.get(category, 0)
        for category in sorted(set(baseline_counts) | set(candidate_counts))
    }


def _segment_deltas(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, float]:
    baseline_splits = _mapping(baseline, "splits")
    candidate_splits = _mapping(candidate, "splits")
    deltas: dict[str, float] = {}
    for visibility in sorted(set(baseline_splits) & set(candidate_splits)):
        baseline_split = baseline_splits[visibility]
        candidate_split = candidate_splits[visibility]
        if not isinstance(baseline_split, dict) or not isinstance(candidate_split, dict):
            continue
        baseline_quality = baseline_split.get("quality")
        candidate_quality = candidate_split.get("quality")
        if not isinstance(baseline_quality, dict) or not isinstance(candidate_quality, dict):
            continue
        before = _accuracy_values(baseline_quality)
        after = _accuracy_values(candidate_quality)
        for path in sorted(set(before) & set(after)):
            deltas[f"{visibility}.{path}"] = round(after[path] - before[path], 6)
    return deltas


def _accuracy_values(value: dict[str, Any], prefix: str = "") -> dict[str, float]:
    result: dict[str, float] = {}
    for key, child in value.items():
        path = f"{prefix}.{key}" if prefix else key
        if key == "accuracy" and isinstance(child, (int, float)):
            result[prefix] = float(child)
        elif isinstance(child, dict):
            result.update(_accuracy_values(child, path))
    return result


def _aggregate_failures(report: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    splits = _mapping(report, "splits")
    for split in splits.values():
        if not isinstance(split, dict):
            continue
        attribution = split.get("failure_attribution", {})
        by_category = attribution.get("by_category", {}) if isinstance(attribution, dict) else {}
        if isinstance(by_category, dict):
            for category, value in by_category.items():
                counts[str(category)] = counts.get(str(category), 0) + int(value)
    return counts
