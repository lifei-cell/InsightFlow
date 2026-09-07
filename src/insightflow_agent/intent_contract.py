from __future__ import annotations

from datetime import date
from typing import Any, Literal, Self

from pydantic import Field, model_validator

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
    current: CandidateTimeRange | None
    baseline: CandidateTimeRange | None
    filters: list[CandidateFilter] = Field(max_length=10)
    change_direction: Literal["increase", "decrease", "absolute"] | None
    sort_direction: Literal["asc", "desc"] | None

    def to_candidate(self) -> ResolvedIntentCandidate | ClarificationCandidate:
        if self.status == "needs_clarification":
            if self.code is None:
                raise ValueError("clarification code is required")
            if any(
                (
                    self.kind is not None,
                    bool(self.metric_ids),
                    bool(self.dimensions),
                    self.current is not None,
                    self.baseline is not None,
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
            or self.current is None
            or self.change_direction is None
            or self.sort_direction is None
        ):
            raise ValueError("resolved intent fields are incomplete")
        return ResolvedIntentCandidate(
            status="resolved",
            kind=self.kind,
            metric_ids=self.metric_ids,
            dimensions=self.dimensions,
            current=self.current,
            baseline=self.baseline,
            filters=self.filters,
            change_direction=self.change_direction,
            sort_direction=self.sort_direction,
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
    schema["$defs"]["CandidateFilter"]["properties"]["dimension"]["enum"] = dimensions
    return _strict_schema_subset(schema)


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
