from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def golden_metric_cases(golden: dict[str, Any]) -> dict[str, list[str]]:
    coverage: dict[str, list[str]] = {}
    for case in golden.get("cases", []):
        request = case.get("request", {})
        metric_ids = request.get("metrics", [])
        if request.get("metric"):
            metric_ids = [request["metric"]]
        for metric_id in metric_ids:
            coverage.setdefault(str(metric_id), []).append(str(case["id"]))
    return coverage


def build_lineage_report(
    raw: dict[str, Any],
    golden: dict[str, Any],
    catalog_hash: str,
    sql_directory: Path,
) -> dict[str, Any]:
    metrics = {metric["id"]: metric for metric in raw["metrics"]}
    golden_coverage = golden_metric_cases(golden)
    sql_consumers = _sql_consumers(sql_directory, set(metrics))
    downstream: dict[str, list[str]] = {metric_id: [] for metric_id in metrics}
    for metric_id, metric in metrics.items():
        for source in metric.get("source", []):
            if source in downstream:
                downstream[source].append(metric_id)

    entries: list[dict[str, Any]] = []
    for metric_id, metric in metrics.items():
        dataset = raw["datasets"][metric["dataset"]]
        schema_columns = set(dataset.get("schema", {}))
        expression = str(metric["expression"])
        columns = sorted(
            column
            for column in schema_columns
            if re.search(rf"\b{re.escape(column)}\b", expression, re.IGNORECASE)
        )
        sources = [str(source) for source in metric.get("source", [])]
        entries.append(
            {
                "metric_id": metric_id,
                "name": metric["name"],
                "owner": metric["owner"],
                "version": metric["version"],
                "status": metric["status"],
                "dataset": metric["dataset"],
                "relation": dataset["relation"],
                "upstream_tables": sorted(source for source in sources if source not in metrics),
                "upstream_metrics": sorted(source for source in sources if source in metrics),
                "expression_columns": columns,
                "dimensions": list(metric["dimensions"]),
                "downstream_metrics": sorted(downstream[metric_id]),
                "golden_cases": sorted(golden_coverage.get(metric_id, [])),
                "sql_assets": sorted(sql_consumers.get(metric_id, [])),
            }
        )
    active = {metric_id for metric_id, metric in metrics.items() if metric["status"] == "active"}
    return {
        "report_version": 1,
        "catalog_version": raw["version"],
        "catalog_hash": catalog_hash,
        "summary": {
            "datasets": len(raw["datasets"]),
            "metrics": len(metrics),
            "active_metrics": len(active),
            "deprecated_metrics": len(metrics) - len(active),
            "active_metrics_without_golden_case": sorted(active - set(golden_coverage)),
        },
        "metrics": entries,
    }


def render_lineage_markdown(report: dict[str, Any], owners: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 语义指标血缘与影响范围",
        "",
        "> 本文由 `semantic/metrics.yaml` 与 `evals/golden_cases.yaml` 自动生成，请勿手工维护。",
        "",
        f"目录版本：`{report['catalog_version']}`；目录哈希：`{report['catalog_hash']}`。",
        "",
        (
            f"共 {summary['datasets']} 个数据集、{summary['metrics']} 个指标；"
            f"active {summary['active_metrics']} 个，deprecated {summary['deprecated_metrics']} 个。"
        ),
        "",
        "## 负责人",
        "",
        "| ID | 团队 | 联系方式 |",
        "| --- | --- | --- |",
    ]
    for owner_id, owner in sorted(owners.items()):
        lines.append(f"| `{owner_id}` | {owner['name']} | `{owner['contact']}` |")
    lines.extend(
        (
            "",
            "## 指标血缘",
            "",
            "| 指标 | 版本/状态 | 负责人 | 执行关系 | 上游 | 下游指标 | Golden Cases | SQL 资产 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        )
    )
    for metric in report["metrics"]:
        upstream = metric["upstream_tables"] + [
            f"metric:{item}" for item in metric["upstream_metrics"]
        ]
        lines.append(
            "| "
            + " | ".join(
                (
                    f"`{metric['metric_id']}` {metric['name']}",
                    f"`{metric['version']}` / `{metric['status']}`",
                    f"`{metric['owner']}`",
                    f"`{metric['relation']}`",
                    _items(upstream),
                    _items(metric["downstream_metrics"]),
                    _items(metric["golden_cases"]),
                    _items(metric["sql_assets"]),
                )
            )
            + " |"
        )
    missing = summary["active_metrics_without_golden_case"]
    lines.extend(("", "## 治理结论", ""))
    lines.append(
        "- 所有 active 指标均有 Golden Case 覆盖。"
        if not missing
        else f"- 缺少 Golden Case：{', '.join(missing)}。"
    )
    lines.append("- 影响分析以数据集、上游表/指标、下游指标、Golden Case 和 SQL 资产为边界。")
    return "\n".join(lines) + "\n"


def build_golden_templates(
    raw: dict[str, Any],
    added_metrics: list[str],
    covered_metrics: set[str],
    catalog_hash: str,
) -> dict[str, Any]:
    metrics = {metric["id"]: metric for metric in raw["metrics"]}
    cases: list[dict[str, Any]] = []
    for metric_id in added_metrics:
        metric = metrics[metric_id]
        if metric["status"] != "active" or metric_id in covered_metrics:
            continue
        dimensions = list(metric["dimensions"])
        dimension = "month" if "date" in dimensions else dimensions[0] if dimensions else None
        request: dict[str, Any] = {
            "metrics": [metric_id],
            "dimensions": [dimension] if dimension else [],
            "time_range": {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"},
            "limit": 20,
        }
        cases.append(
            {
                "id": f"TEMPLATE_{metric_id.upper()}",
                "kind": "query",
                "request": request,
                "todo": "replace dates and add deterministic expected_first assertions",
            }
        )
    return {
        "template_version": 1,
        "catalog_hash": catalog_hash,
        "cases": cases,
    }


def _sql_consumers(directory: Path, metric_ids: set[str]) -> dict[str, list[str]]:
    consumers: dict[str, list[str]] = {}
    if not directory.exists():
        return consumers
    for path in sorted(directory.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        for metric_id in metric_ids:
            if re.search(rf"\b{re.escape(metric_id)}\b", sql, re.IGNORECASE):
                consumers.setdefault(metric_id, []).append(path.name)
    return consumers


def _items(values: list[str]) -> str:
    return ", ".join(f"`{value}`" for value in values) if values else "-"
