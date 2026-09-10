from pathlib import Path

import pytest
import yaml

from insightflow_query.catalog import SemanticCatalog
from insightflow_query.errors import SemanticQueryError


def test_catalog_exposes_executable_public_contract():
    catalog = SemanticCatalog.load()
    contract = catalog.public_contract()
    assert len(contract["catalog_hash"]) == 64
    assert len(contract["metrics"]) == 13
    assert {metric["id"] for metric in contract["metrics"]} >= {"gmv", "gross_profit", "cac", "cvr"}
    assert "expression" not in contract["metrics"][0]
    assert contract["metrics"][0]["owner"] == "commerce_analytics"
    assert contract["metrics"][0]["version"] == "1.0.0"
    assert contract["metrics"][0]["status"] == "active"
    assert "month" in catalog.context("gmv").dimensions


def test_catalog_rejects_unsafe_trusted_expression(artifact_dir: Path):
    source = Path("semantic/metrics.yaml")
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    raw["metrics"][0]["expression"] = "SUM(gmv); DROP TABLE orders"
    path = artifact_dir / "unsafe.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SemanticQueryError, match="unsafe SQL expression"):
        SemanticCatalog.load(path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("owner", "missing_team", "unknown owner"),
        ("version", "1", "invalid semantic version"),
        ("status", "retired", "invalid status"),
    ],
)
def test_catalog_rejects_invalid_metric_governance(
    artifact_dir: Path, field: str, value: str, message: str
):
    raw = yaml.safe_load(Path("semantic/metrics.yaml").read_text(encoding="utf-8"))
    raw["metrics"][0][field] = value
    path = artifact_dir / f"invalid-{field}.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    with pytest.raises(SemanticQueryError, match=message):
        SemanticCatalog.load(path)


def test_deprecated_metric_requires_replacement_metadata(artifact_dir: Path):
    raw = yaml.safe_load(Path("semantic/metrics.yaml").read_text(encoding="utf-8"))
    raw["metrics"][0]["status"] = "deprecated"
    path = artifact_dir / "invalid-deprecation.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    with pytest.raises(SemanticQueryError, match="requires deprecated_since"):
        SemanticCatalog.load(path)
