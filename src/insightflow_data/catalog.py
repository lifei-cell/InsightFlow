from __future__ import annotations

from pathlib import Path

import yaml

from .config import ROOT

DEFAULT_CATALOG = ROOT / "semantic" / "metrics.yaml"
DEFAULT_DOCUMENT = ROOT / "docs" / "metrics.md"


def render_metric_document(catalog_path: Path = DEFAULT_CATALOG) -> str:
    catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
    lines = [
        "# 指标口径",
        "",
        "> 本文由 `semantic/metrics.yaml` 生成；YAML 是唯一指标真源，请勿直接维护本文口径。",
        "",
        f"业务时区：`{catalog['timezone']}`。有效订单状态：`{', '.join(catalog['valid_order_statuses'])}`。",
        "",
    ]
    labels = (
        ("owner", "负责人"),
        ("version", "指标版本"),
        ("status", "状态"),
        ("definition", "定义"),
        ("formula", "公式"),
        ("source", "数据来源"),
        ("time_field", "时间字段"),
        ("grain", "计算粒度"),
        ("filters", "过滤条件"),
        ("dimensions", "分析维度"),
        ("unit", "单位"),
        ("zero_division", "除零规则"),
        ("dataset", "执行数据集"),
        ("expression", "SQL 聚合表达式"),
    )
    for metric in catalog["metrics"]:
        lines.extend((f"## {metric['name']} (`{metric['id']}`)", ""))
        for key, label in labels:
            value = metric[key]
            rendered = ", ".join(str(item) for item in value) if isinstance(value, list) else str(value)
            lines.append(f"- {label}：{rendered}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_metric_document(output_path: Path = DEFAULT_DOCUMENT) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_metric_document(), encoding="utf-8")
