from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import yaml

from insightflow_data.catalog_compatibility import build_release_contract, compare_catalogs
from insightflow_data.catalog_governance import govern_catalog, main
from insightflow_data.catalog_lineage import build_golden_templates, golden_metric_cases
from insightflow_query.catalog import SemanticCatalog

CATALOG_PATH = Path("semantic/metrics.yaml")
BASELINE_PATH = Path("semantic/catalog-baseline.yaml")
GOLDEN_PATH = Path("evals/golden_cases.yaml")


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_release_baseline_matches_current_catalog_contract():
    assert _load(BASELINE_PATH) == build_release_contract(_load(CATALOG_PATH))


def test_compatibility_detects_breaking_semantic_change_even_with_version_bump():
    candidate = deepcopy(_load(CATALOG_PATH))
    candidate["version"] = 3
    candidate["metrics"][0]["expression"] = "SUM(gmv) * 2"
    candidate["metrics"][0]["version"] = "2.0.0"

    report = compare_catalogs(_load(BASELINE_PATH), candidate)

    assert report["compatible"] is False
    assert report["affected_metrics"] == ["gmv"]
    assert any(issue["change"] == "semantic_contract_changed" for issue in report["issues"])


def test_compatibility_requires_version_bump_for_metadata_change():
    candidate = deepcopy(_load(CATALOG_PATH))
    candidate["metrics"][0]["definition"] += " 补充说明。"

    report = compare_catalogs(_load(BASELINE_PATH), candidate)

    assert report["compatible"] is False
    assert any(issue["change"] == "changed_without_version_bump" for issue in report["issues"])


def test_new_metric_gets_golden_case_template():
    raw = deepcopy(_load(CATALOG_PATH))
    raw["version"] = 3
    metric = deepcopy(raw["metrics"][0])
    metric.update({"id": "net_gmv", "name": "Net GMV", "expression": "SUM(revenue)"})
    raw["metrics"].append(metric)

    compatibility = compare_catalogs(_load(BASELINE_PATH), raw)
    templates = build_golden_templates(
        raw,
        compatibility["added_metrics"],
        set(golden_metric_cases(_load(GOLDEN_PATH))),
        "catalog-hash",
    )

    assert compatibility["compatible"] is True
    assert compatibility["added_metrics"] == ["net_gmv"]
    assert templates["cases"][0]["id"] == "TEMPLATE_NET_GMV"
    assert templates["cases"][0]["request"]["metrics"] == ["net_gmv"]


def test_new_metric_blocks_governance_until_generated_template_becomes_golden_case(
    artifact_dir: Path,
):
    raw = deepcopy(_load(CATALOG_PATH))
    raw["version"] = 3
    metric = deepcopy(raw["metrics"][0])
    metric.update({"id": "net_gmv", "name": "Net GMV", "expression": "SUM(revenue)"})
    raw["metrics"].append(metric)
    candidate = artifact_dir / "candidate.yaml"
    candidate.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    report, _, templates = govern_catalog(candidate, BASELINE_PATH, GOLDEN_PATH)

    assert report["passed"] is False
    assert report["compatibility"]["compatible"] is True
    assert report["golden_cases"]["missing_active_metrics"] == ["net_gmv"]
    assert templates["cases"][0]["id"] == "TEMPLATE_NET_GMV"


def test_governance_report_and_committed_lineage_are_current():
    report, lineage, templates = govern_catalog(
        CATALOG_PATH,
        BASELINE_PATH,
        GOLDEN_PATH,
        expected_lineage_path=Path("docs/semantic-catalog-lineage.md"),
    )

    assert report["passed"] is True
    assert report["schema_drift"]["status"] == "skipped"
    assert report["golden_cases"]["missing_active_metrics"] == []
    assert report["lineage"]["current"] is True
    assert templates["cases"] == []
    assert lineage == Path("docs/semantic-catalog-lineage.md").read_text(encoding="utf-8")


def test_cli_writes_machine_readable_reports(artifact_dir: Path):
    report = artifact_dir / "governance.json"
    lineage = artifact_dir / "lineage.md"
    templates = artifact_dir / "templates.yaml"
    release_contract = artifact_dir / "release-contract.yaml"

    exit_code = main(
        [
            "--report-output",
            str(report),
            "--lineage-output",
            str(lineage),
            "--golden-template-output",
            str(templates),
            "--release-contract-output",
            str(release_contract),
            "--check-lineage",
            "docs/semantic-catalog-lineage.md",
        ]
    )

    assert exit_code == 0
    assert '"passed": true' in report.read_text(encoding="utf-8")
    assert lineage.read_text(encoding="utf-8").startswith("# 语义指标血缘与影响范围")
    assert yaml.safe_load(templates.read_text(encoding="utf-8"))["cases"] == []
    assert yaml.safe_load(release_contract.read_text(encoding="utf-8")) == _load(BASELINE_PATH)
    assert SemanticCatalog.load().version == 2
