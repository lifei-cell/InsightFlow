from __future__ import annotations

import hashlib
import json
from typing import Any

SEMANTIC_FIELDS = (
    "name",
    "definition",
    "formula",
    "source",
    "time_field",
    "grain",
    "filters",
    "dimensions",
    "unit",
    "zero_division",
    "dataset",
    "expression",
    "owner",
    "status",
    "deprecated_since",
    "replacement_metric_id",
)
BREAKING_FIELDS = frozenset(
    {
        "formula",
        "source",
        "time_field",
        "grain",
        "filters",
        "unit",
        "zero_division",
        "dataset",
        "expression",
    }
)


def build_release_contract(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_version": 1,
        "catalog_version": raw["version"],
        "datasets": {
            dataset_id: {
                "relation": value["relation"],
                "signature": _signature(value),
            }
            for dataset_id, value in sorted(raw["datasets"].items())
        },
        "metrics": {
            metric["id"]: {
                "version": metric["version"],
                "dataset": metric["dataset"],
                "status": metric["status"],
                "dimensions": metric["dimensions"],
                "semantic_signature": _signature(
                    {field: metric.get(field) for field in BREAKING_FIELDS}
                ),
                "metadata_signature": _signature(
                    {
                        field: metric.get(field)
                        for field in SEMANTIC_FIELDS
                        if field not in BREAKING_FIELDS and field != "dimensions"
                    }
                ),
            }
            for metric in raw["metrics"]
        },
    }


def compare_catalogs(baseline: dict[str, Any], candidate_raw: dict[str, Any]) -> dict[str, Any]:
    candidate = build_release_contract(candidate_raw)
    issues: list[dict[str, Any]] = []
    baseline_datasets = baseline.get("datasets", {})
    candidate_datasets = candidate["datasets"]
    baseline_metrics = baseline.get("metrics", {})
    candidate_metrics = candidate["metrics"]

    for dataset_id in sorted(set(baseline_datasets) | set(candidate_datasets)):
        before = baseline_datasets.get(dataset_id)
        after = candidate_datasets.get(dataset_id)
        if before == after:
            continue
        affected = sorted(
            {
                metric_id
                for metrics in (baseline_metrics, candidate_metrics)
                for metric_id, metric in metrics.items()
                if metric.get("dataset") == dataset_id
            }
        )
        change = "removed" if after is None else "added" if before is None else "changed"
        issues.append(
            {
                "severity": "compatible" if change == "added" else "breaking",
                "scope": "dataset",
                "id": dataset_id,
                "change": change,
                "fields": _changed_fields(before or {}, after or {}),
                "affected_metrics": affected,
            }
        )

    added_metrics = sorted(set(candidate_metrics) - set(baseline_metrics))
    removed_metrics = sorted(set(baseline_metrics) - set(candidate_metrics))
    for metric_id in removed_metrics:
        issues.append(
            {
                "severity": "breaking",
                "scope": "metric",
                "id": metric_id,
                "change": "removed",
                "fields": [],
                "affected_metrics": [metric_id],
            }
        )

    for metric_id in sorted(set(baseline_metrics) & set(candidate_metrics)):
        before = baseline_metrics[metric_id]
        after = candidate_metrics[metric_id]
        fields = _changed_fields(before, after, ignored={"version"})
        before_version = _semantic_version(str(before.get("version", "0.0.0")))
        after_version = _semantic_version(str(after.get("version", "0.0.0")))
        if after_version < before_version:
            issues.append(
                _metric_issue(metric_id, "breaking", "version_decreased", ["version"])
            )
        if fields and after_version <= before_version:
            issues.append(
                _metric_issue(metric_id, "breaking", "changed_without_version_bump", fields)
            )
        breaking = ["semantic_contract"] if "semantic_signature" in fields else []
        removed_dimensions = set(before.get("dimensions") or []) - set(after.get("dimensions") or [])
        if removed_dimensions:
            breaking.append("dimensions")
        if breaking:
            issues.append(_metric_issue(metric_id, "breaking", "semantic_contract_changed", breaking))
        elif fields:
            issues.append(_metric_issue(metric_id, "compatible", "metadata_extended", fields))

    baseline_version = int(baseline.get("catalog_version", 0))
    candidate_version = int(candidate["catalog_version"])
    changed = bool(issues or added_metrics or removed_metrics)
    if candidate_version < baseline_version:
        issues.append(
            {
                "severity": "breaking",
                "scope": "catalog",
                "id": "catalog",
                "change": "version_decreased",
                "fields": ["catalog_version"],
                "affected_metrics": sorted(candidate_metrics),
            }
        )
    elif changed and candidate_version <= baseline_version:
        issues.append(
            {
                "severity": "breaking",
                "scope": "catalog",
                "id": "catalog",
                "change": "changed_without_catalog_version_bump",
                "fields": ["catalog_version"],
                "affected_metrics": sorted(candidate_metrics),
            }
        )

    breaking_issues = [issue for issue in issues if issue["severity"] == "breaking"]
    return {
        "baseline_catalog_version": baseline.get("catalog_version"),
        "candidate_catalog_version": candidate["catalog_version"],
        "compatible": not breaking_issues,
        "added_metrics": added_metrics,
        "removed_metrics": removed_metrics,
        "issues": issues,
        "affected_metrics": sorted(
            {
                metric_id
                for issue in issues
                for metric_id in issue.get("affected_metrics", [])
            }
        ),
    }


def _metric_issue(metric_id: str, severity: str, change: str, fields: list[str]) -> dict[str, Any]:
    return {
        "severity": severity,
        "scope": "metric",
        "id": metric_id,
        "change": change,
        "fields": sorted(set(fields)),
        "affected_metrics": [metric_id],
    }


def _changed_fields(
    before: dict[str, Any],
    after: dict[str, Any],
    ignored: set[str] | None = None,
) -> list[str]:
    ignored = ignored or set()
    return sorted(
        field
        for field in set(before) | set(after)
        if field not in ignored and before.get(field) != after.get(field)
    )


def _semantic_version(value: str) -> tuple[int, int, int]:
    try:
        parts = tuple(int(part) for part in value.split("."))
    except ValueError:
        return (0, 0, 0)
    return parts if len(parts) == 3 else (0, 0, 0)


def _signature(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
