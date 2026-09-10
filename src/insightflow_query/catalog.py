from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from insightflow_data.config import ROOT

from .errors import SemanticQueryError
from .models import MetricContext

DEFAULT_CATALOG_PATH = ROOT / "semantic" / "metrics.yaml"
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
RELATION = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)?$")
SEMANTIC_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


@dataclass(frozen=True)
class DatasetDefinition:
    id: str
    relation: str
    time_field: str
    dimensions: dict[str, str]
    schema: dict[str, str]


@dataclass(frozen=True)
class MetricDefinition:
    id: str
    name: str
    definition: str
    formula: str
    unit: str
    dataset: str
    expression: str
    time_field: str
    dimensions: tuple[str, ...]
    owner: str
    version: str
    status: Literal["active", "deprecated"]
    deprecated_since: int | None
    replacement_metric_id: str | None

    def supports(self, dimension: str) -> bool:
        return dimension in self.dimensions or (dimension == "month" and "date" in self.dimensions)


class SemanticCatalog:
    def __init__(self, raw: dict[str, Any], source_path: Path):
        self.raw = raw
        self.source_path = source_path
        canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.hash = hashlib.sha256(canonical).hexdigest()
        self.version = _positive_int(raw.get("version"), "catalog version")
        self.owners = self._load_owners(raw.get("owners", {}))
        self.dimension_metadata = raw.get("dimension_metadata", {})
        self.datasets = self._load_datasets(raw.get("datasets", {}))
        self.metrics = self._load_metrics(raw.get("metrics", []))
        self._validate_cross_references()

    @classmethod
    def load(cls, path: Path = DEFAULT_CATALOG_PATH) -> SemanticCatalog:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")), path)

    @staticmethod
    def _safe_expression(value: str, label: str) -> str:
        if not value.strip() or any(token in value for token in (";", "--", "/*", "*/")):
            raise SemanticQueryError(f"unsafe SQL expression in {label}")
        return value.strip()

    def _load_datasets(self, raw_datasets: dict[str, Any]) -> dict[str, DatasetDefinition]:
        datasets: dict[str, DatasetDefinition] = {}
        for dataset_id, value in raw_datasets.items():
            if not IDENTIFIER.fullmatch(dataset_id) or not RELATION.fullmatch(value["relation"]):
                raise SemanticQueryError(f"invalid dataset identifier or relation: {dataset_id}")
            time_field = self._safe_expression(str(value["time_field"]), f"dataset {dataset_id} time_field")
            dimensions = {
                name: self._safe_expression(str(expression), f"dimension {dataset_id}.{name}")
                for name, expression in value.get("dimensions", {}).items()
            }
            if any(not IDENTIFIER.fullmatch(name) for name in dimensions):
                raise SemanticQueryError(f"invalid dimension identifier in dataset {dataset_id}")
            schema = {
                str(name): str(data_type).strip()
                for name, data_type in value.get("schema", {}).items()
            }
            if not schema or any(
                not IDENTIFIER.fullmatch(name) or not data_type for name, data_type in schema.items()
            ):
                raise SemanticQueryError(f"invalid or empty schema contract in dataset {dataset_id}")
            datasets[dataset_id] = DatasetDefinition(
                dataset_id, value["relation"], time_field, dimensions, schema
            )
        if not datasets:
            raise SemanticQueryError("semantic catalog must define datasets")
        return datasets

    def _load_metrics(self, raw_metrics: list[dict[str, Any]]) -> dict[str, MetricDefinition]:
        metrics: dict[str, MetricDefinition] = {}
        for value in raw_metrics:
            metric_id = value["id"]
            if not IDENTIFIER.fullmatch(metric_id) or metric_id in metrics:
                raise SemanticQueryError(f"invalid or duplicate metric id: {metric_id}")
            owner = str(value.get("owner", ""))
            version = str(value.get("version", ""))
            status = value.get("status")
            if owner not in self.owners:
                raise SemanticQueryError(f"metric {metric_id} references unknown owner {owner}")
            if not SEMANTIC_VERSION.fullmatch(version):
                raise SemanticQueryError(f"metric {metric_id} has invalid semantic version {version}")
            if status not in {"active", "deprecated"}:
                raise SemanticQueryError(f"metric {metric_id} has invalid status {status}")
            deprecated_since = value.get("deprecated_since")
            replacement = value.get("replacement_metric_id")
            if status == "deprecated" and (
                not isinstance(deprecated_since, int) or deprecated_since < 1 or not replacement
            ):
                raise SemanticQueryError(
                    f"deprecated metric {metric_id} requires deprecated_since and replacement_metric_id"
                )
            if status == "active" and (deprecated_since is not None or replacement is not None):
                raise SemanticQueryError(f"active metric {metric_id} cannot define deprecation metadata")
            metrics[metric_id] = MetricDefinition(
                id=metric_id,
                name=value["name"],
                definition=value["definition"],
                formula=value["formula"],
                unit=value["unit"],
                dataset=value["dataset"],
                expression=self._safe_expression(str(value["expression"]), f"metric {metric_id}"),
                time_field=value["time_field"],
                dimensions=tuple(value["dimensions"]),
                owner=owner,
                version=version,
                status=status,
                deprecated_since=deprecated_since,
                replacement_metric_id=replacement,
            )
        if not metrics:
            raise SemanticQueryError("semantic catalog must define metrics")
        return metrics

    def _validate_cross_references(self) -> None:
        for metric in self.metrics.values():
            if metric.dataset not in self.datasets:
                raise SemanticQueryError(f"metric {metric.id} references unknown dataset {metric.dataset}")
            dataset = self.datasets[metric.dataset]
            missing = [name for name in metric.dimensions if name not in dataset.dimensions]
            if missing:
                raise SemanticQueryError(f"metric {metric.id} has unmapped dimensions: {missing}")
            if (
                metric.replacement_metric_id is not None
                and metric.replacement_metric_id not in self.metrics
            ):
                raise SemanticQueryError(
                    f"metric {metric.id} references unknown replacement {metric.replacement_metric_id}"
                )

    @staticmethod
    def _load_owners(raw_owners: dict[str, Any]) -> dict[str, dict[str, str]]:
        owners: dict[str, dict[str, str]] = {}
        for owner_id, value in raw_owners.items():
            if (
                not IDENTIFIER.fullmatch(owner_id)
                or not isinstance(value, dict)
                or not str(value.get("name", "")).strip()
                or not str(value.get("contact", "")).strip()
            ):
                raise SemanticQueryError(f"invalid metric owner: {owner_id}")
            owners[owner_id] = {
                "name": str(value["name"]).strip(),
                "contact": str(value["contact"]).strip(),
            }
        if not owners:
            raise SemanticQueryError("semantic catalog must define metric owners")
        return owners

    def metric(self, metric_id: str) -> MetricDefinition:
        try:
            return self.metrics[metric_id]
        except KeyError as exc:
            raise SemanticQueryError(f"unknown metric: {metric_id}") from exc

    def dataset_for(self, metric_ids: list[str]) -> DatasetDefinition:
        metrics = [self.metric(metric_id) for metric_id in metric_ids]
        datasets = {metric.dataset for metric in metrics}
        if len(datasets) != 1:
            raise SemanticQueryError("all metrics in one query must use the same dataset")
        return self.datasets[datasets.pop()]

    def validate_dimensions(self, metrics: list[MetricDefinition], dimensions: list[str]) -> None:
        duplicates = {name for name in dimensions if dimensions.count(name) > 1}
        if duplicates:
            raise SemanticQueryError(f"duplicate dimensions: {sorted(duplicates)}")
        for dimension in dimensions:
            if any(not metric.supports(dimension) for metric in metrics):
                raise SemanticQueryError(f"dimension {dimension} is not supported by every selected metric")
            if dimension not in self.datasets[metrics[0].dataset].dimensions:
                raise SemanticQueryError(f"dimension {dimension} is not mapped in the selected dataset")

    def context(self, metric_id: str) -> MetricContext:
        metric = self.metric(metric_id)
        dataset = self.datasets[metric.dataset]
        dimensions = list(metric.dimensions)
        if "date" in dimensions and "month" not in dimensions:
            dimensions.insert(1, "month")
        return MetricContext(
            id=metric.id,
            name=metric.name,
            definition=metric.definition,
            formula=metric.formula,
            unit=metric.unit,
            dataset=metric.dataset,
            time_field=dataset.time_field,
            dimensions=dimensions,
            owner=metric.owner,
            version=metric.version,
            status=metric.status,
            deprecated_since=metric.deprecated_since,
            replacement_metric_id=metric.replacement_metric_id,
        )

    def public_contract(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "timezone": self.raw["timezone"],
            "catalog_hash": self.hash,
            "dimensions": self.dimension_metadata,
            "metrics": [self.context(metric_id).model_dump() for metric_id in self.metrics],
        }


def _positive_int(value: Any, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise SemanticQueryError(f"{label} must be a positive integer")
    return value
