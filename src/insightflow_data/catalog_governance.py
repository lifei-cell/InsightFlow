from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from insightflow_query.catalog import SemanticCatalog

from .catalog_compatibility import build_release_contract, compare_catalogs
from .catalog_lineage import (
    build_golden_templates,
    build_lineage_report,
    golden_metric_cases,
    render_lineage_markdown,
)
from .config import ROOT
from .schema_drift import inspect_schema_drift

DEFAULT_CATALOG = ROOT / "semantic" / "metrics.yaml"
DEFAULT_BASELINE = ROOT / "semantic" / "catalog-baseline.yaml"
DEFAULT_GOLDEN = ROOT / "evals" / "golden_cases.yaml"
DEFAULT_LINEAGE = ROOT / "docs" / "semantic-catalog-lineage.md"


def govern_catalog(
    catalog_path: Path,
    baseline_path: Path,
    golden_path: Path,
    *,
    dsn: str | None = None,
    require_schema: bool = False,
    sql_directory: Path = ROOT / "sql" / "analysis",
    expected_lineage_path: Path | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    catalog = SemanticCatalog.load(catalog_path)
    raw = _load_mapping(catalog_path)
    baseline = _load_mapping(baseline_path)
    golden = _load_mapping(golden_path)
    compatibility = compare_catalogs(baseline, raw)
    schema = (
        inspect_schema_drift(dsn, raw["datasets"])
        if dsn
        else {"status": "required_but_missing" if require_schema else "skipped", "datasets": []}
    )
    lineage = build_lineage_report(raw, golden, catalog.hash, sql_directory)
    lineage_markdown = render_lineage_markdown(lineage, raw["owners"])
    covered_metrics = set(golden_metric_cases(golden))
    active_metrics = {
        metric["id"] for metric in raw["metrics"] if metric["status"] == "active"
    }
    missing_golden = sorted(active_metrics - covered_metrics)
    templates = build_golden_templates(
        raw,
        compatibility["added_metrics"],
        covered_metrics,
        catalog.hash,
    )
    lineage_current = (
        True
        if expected_lineage_path is None
        else expected_lineage_path.exists()
        and expected_lineage_path.read_text(encoding="utf-8") == lineage_markdown
    )
    passed = (
        compatibility["compatible"]
        and schema["status"] in {"passed", "skipped"}
        and not missing_golden
        and lineage_current
    )
    report = {
        "governance_version": 1,
        "catalog_version": catalog.version,
        "catalog_hash": catalog.hash,
        "passed": passed,
        "compatibility": compatibility,
        "schema_drift": schema,
        "golden_cases": {
            "covered_metrics": sorted(covered_metrics & active_metrics),
            "missing_active_metrics": missing_golden,
            "generated_template_cases": len(templates["cases"]),
        },
        "lineage": {
            "current": lineage_current,
            **lineage,
        },
    }
    return report, lineage_markdown, templates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insightflow-catalog-governance")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--dsn")
    parser.add_argument("--require-schema", action="store_true")
    parser.add_argument("--report-output", type=Path)
    parser.add_argument("--lineage-output", type=Path)
    parser.add_argument("--golden-template-output", type=Path)
    parser.add_argument("--release-contract-output", type=Path)
    parser.add_argument("--check-lineage", type=Path)
    args = parser.parse_args(argv)
    report, lineage, templates = govern_catalog(
        args.catalog,
        args.baseline,
        args.golden,
        dsn=args.dsn,
        require_schema=args.require_schema,
        expected_lineage_path=args.check_lineage,
    )
    if args.report_output:
        _write(args.report_output, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.lineage_output:
        _write(args.lineage_output, lineage)
    if args.golden_template_output:
        _write(
            args.golden_template_output,
            yaml.safe_dump(templates, allow_unicode=True, sort_keys=False),
        )
    if args.release_contract_output:
        _write(
            args.release_contract_output,
            yaml.safe_dump(
                build_release_contract(_load_mapping(args.catalog)),
                allow_unicode=True,
                sort_keys=False,
            ),
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


def _load_mapping(path: Path) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected YAML mapping: {path}")
    return value


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
