from pathlib import Path

import yaml

from insightflow_data.catalog import render_metric_document

ROOT = Path(__file__).resolve().parents[1]


def test_metric_catalog_has_required_contract_fields():
    catalog = yaml.safe_load((ROOT / "semantic" / "metrics.yaml").read_text(encoding="utf-8"))
    expected = {
        "gmv",
        "order_count",
        "revenue",
        "gross_profit",
        "gross_margin",
        "discount_rate",
        "aov",
        "refund_rate",
        "cac",
        "cvr",
        "roi",
        "roas",
    }
    metrics = {metric["id"]: metric for metric in catalog["metrics"]}
    assert expected <= set(metrics)
    required = {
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
    }
    for metric in metrics.values():
        assert required <= set(metric)


def test_exactly_24_analysis_queries_are_delivered():
    queries = sorted((ROOT / "sql" / "analysis").glob("*.sql"))
    assert len(queries) == 24
    assert all(
        path.read_text(encoding="utf-8").lstrip().upper().startswith(("SELECT", "WITH")) for path in queries
    )


def test_metric_document_is_generated_from_catalog():
    assert (ROOT / "docs" / "metrics.md").read_text(encoding="utf-8") == render_metric_document()
