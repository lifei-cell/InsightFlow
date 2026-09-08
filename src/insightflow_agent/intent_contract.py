from __future__ import annotations

from datetime import date
from typing import Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from insightflow_query.catalog import SemanticCatalog

from .models import ClarificationCode, StrictModel


class CandidateTimeRange(StrictModel):
    start: date
    end: date

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end < self.start:
            raise ValueError("time range end must not be before start")
        if (self.end - self.start).days > 366:
            raise ValueError("time range must not exceed 367 inclusive days")
        return self


class CandidateFilter(StrictModel):
    dimension: str
    operator: Literal["eq", "neq", "in", "not_in"]
    value: str | int | float | list[str | int | float]

    @model_validator(mode="after")
    def validate_value_shape(self) -> Self:
        expects_list = self.operator in {"in", "not_in"}
        if expects_list and (not isinstance(self.value, list) or not self.value):
            raise ValueError(f"operator {self.operator} requires a non-empty list")
        if not expects_list and isinstance(self.value, list):
            raise ValueError(f"operator {self.operator} requires a scalar")
        return self


class IntentTimeRangePayload(StrictModel):
    start: date | None
    end: date | None

    @model_validator(mode="after")
    def validate_presence(self) -> Self:
        if (self.start is None) != (self.end is None):
            raise ValueError("time range start and end must both be present or null")
        return self

    def to_candidate(self) -> CandidateTimeRange | None:
        if self.start is None or self.end is None:
            return None
        return CandidateTimeRange(start=self.start, end=self.end)


class IntentFilterPayload(StrictModel):
    dimension: str
    operator: Literal["eq", "neq", "in", "not_in"]
    value: list[str | int | float]

    @field_validator("value", mode="before")
    @classmethod
    def normalize_scalar_value(cls, value: Any) -> Any:
        return value if isinstance(value, list) else [value]

    def to_candidate(self) -> CandidateFilter:
        if not self.value:
            raise ValueError("filter value must not be empty")
        if self.operator in {"eq", "neq"}:
            if len(self.value) != 1:
                raise ValueError(f"operator {self.operator} requires exactly one value")
            value: str | int | float | list[str | int | float] = self.value[0]
        else:
            value = self.value
        return CandidateFilter(dimension=self.dimension, operator=self.operator, value=value)


class ResolvedIntentCandidate(StrictModel):
    status: Literal["resolved"]
    kind: Literal["query", "compare", "root_cause"]
    metric_ids: list[str] = Field(min_length=1, max_length=5)
    dimensions: list[str] = Field(max_length=5)
    current: CandidateTimeRange
    baseline: CandidateTimeRange | None
    filters: list[CandidateFilter] = Field(max_length=10)
    change_direction: Literal["increase", "decrease", "absolute"]
    sort_direction: Literal["asc", "desc"]

    @model_validator(mode="after")
    def validate_comparison_shape(self) -> Self:
        if self.kind in {"compare", "root_cause"} and self.baseline is None:
            raise ValueError(f"{self.kind} intent requires a baseline period")
        if self.kind == "query" and self.baseline is not None:
            raise ValueError("query intent must not contain a baseline period")
        if self.kind != "query" and len(self.metric_ids) != 1:
            raise ValueError("comparison and root-cause intents require one metric")
        return self


class ClarificationCandidate(StrictModel):
    status: Literal["needs_clarification"]
    code: ClarificationCode


class IntentProviderOutput(StrictModel):
    status: Literal["resolved", "needs_clarification"]
    code: ClarificationCode | None
    kind: Literal["query", "compare", "root_cause"] | None
    metric_ids: list[str] = Field(max_length=5)
    dimensions: list[str] = Field(max_length=5)
    current: IntentTimeRangePayload
    baseline: IntentTimeRangePayload
    filters: list[IntentFilterPayload] = Field(max_length=10)
    change_direction: Literal["increase", "decrease", "absolute"] | None
    sort_direction: Literal["asc", "desc"] | None

    @field_validator("current", "baseline", mode="before")
    @classmethod
    def normalize_missing_range(cls, value: Any) -> Any:
        return {"start": None, "end": None} if value is None else value

    def to_candidate(self) -> ResolvedIntentCandidate | ClarificationCandidate:
        current = self.current.to_candidate()
        baseline = self.baseline.to_candidate()
        if self.status == "needs_clarification":
            if self.code is None:
                raise ValueError("clarification code is required")
            if any(
                (
                    self.kind is not None,
                    bool(self.metric_ids),
                    bool(self.dimensions),
                    current is not None,
                    baseline is not None,
                    bool(self.filters),
                    self.change_direction is not None,
                    self.sort_direction is not None,
                )
            ):
                raise ValueError("clarification output must not contain an intent")
            return ClarificationCandidate(status=self.status, code=self.code)
        if (
            self.code is not None
            or self.kind is None
            or current is None
        ):
            raise ValueError("resolved intent fields are incomplete")
        return ResolvedIntentCandidate(
            status="resolved",
            kind=self.kind,
            metric_ids=self.metric_ids,
            dimensions=self.dimensions,
            current=current,
            baseline=baseline,
            filters=[item.to_candidate() for item in self.filters],
            change_direction=self.change_direction or "absolute",
            sort_direction=self.sort_direction or "desc",
        )


def intent_schema(catalog: SemanticCatalog) -> dict[str, Any]:
    schema = IntentProviderOutput.model_json_schema()
    metric_ids = list(catalog.metrics)
    dimensions = sorted(
        {
            dimension
            for metric in catalog.metrics.values()
            for dimension in metric.dimensions
        }
        | {"month"}
    )
    resolved = schema["properties"]
    resolved["metric_ids"]["items"]["enum"] = metric_ids
    resolved["dimensions"]["items"]["enum"] = dimensions
    schema["$defs"]["IntentFilterPayload"]["properties"]["dimension"]["enum"] = dimensions
    strict_schema = _strict_schema_subset(schema)
    return _with_explicit_union_types(strict_schema, strict_schema)


def _strict_schema_subset(value: Any) -> Any:
    if isinstance(value, dict):
        unsupported = {"title", "format", "minItems", "maxItems"}
        return {
            key: _strict_schema_subset(item)
            for key, item in value.items()
            if key not in unsupported
        }
    if isinstance(value, list):
        return [_strict_schema_subset(item) for item in value]
    return value


def _with_explicit_union_types(value: Any, root: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        normalized = {
            key: _with_explicit_union_types(item, root)
            for key, item in value.items()
        }
        if "anyOf" in normalized and "type" not in normalized:
            types: list[str] = []
            for option in normalized["anyOf"]:
                option_type = _schema_type(option, root)
                option_types = option_type if isinstance(option_type, list) else [option_type]
                types.extend(item for item in option_types if item and item not in types)
            if types:
                normalized["type"] = types
        return normalized
    if isinstance(value, list):
        return [_with_explicit_union_types(item, root) for item in value]
    return value


def _schema_type(value: Any, root: dict[str, Any]) -> str | list[str] | None:
    if not isinstance(value, dict):
        return None
    schema_type = value.get("type")
    if isinstance(schema_type, (str, list)):
        return schema_type
    reference = value.get("$ref")
    if not isinstance(reference, str) or not reference.startswith("#/"):
        return None
    resolved: Any = root
    for component in reference[2:].split("/"):
        if not isinstance(resolved, dict):
            return None
        resolved = resolved.get(component)
    return resolved.get("type") if isinstance(resolved, dict) else None


def semantic_contract(catalog: SemanticCatalog) -> dict[str, Any]:
    return {
        "catalog_version": str(catalog.raw["version"]),
        "timezone": catalog.raw["timezone"],
        "metrics": [
            {
                "id": metric.id,
                "name": metric.name,
                "definition": metric.definition,
                "unit": metric.unit,
                "dimensions": list(metric.dimensions),
            }
            for metric in catalog.metrics.values()
        ],
    }
