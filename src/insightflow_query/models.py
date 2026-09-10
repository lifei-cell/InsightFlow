from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Scalar = str | int | float


class TimeRange(BaseModel):
    start: date
    end: date

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end < self.start:
            raise ValueError("time range end must not be before start")
        if (self.end - self.start).days > 366:
            raise ValueError("time range must not exceed 367 inclusive days")
        return self


class SemanticFilter(BaseModel):
    dimension: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    operator: Literal["eq", "neq", "in", "not_in"] = "eq"
    value: Scalar | list[Scalar]

    @model_validator(mode="after")
    def validate_value_shape(self) -> Self:
        expects_list = self.operator in {"in", "not_in"}
        if expects_list and (not isinstance(self.value, list) or not self.value):
            raise ValueError(f"operator {self.operator} requires a non-empty list")
        if not expects_list and isinstance(self.value, list):
            raise ValueError(f"operator {self.operator} requires a scalar")
        return self


class SortSpec(BaseModel):
    field: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    direction: Literal["asc", "desc"] = "desc"


class AnalysisRequest(BaseModel):
    metrics: list[str] = Field(min_length=1, max_length=5)
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    time_range: TimeRange
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=100, ge=1, le=1000)


class CompareRequest(BaseModel):
    metric: str
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    current: TimeRange
    baseline: TimeRange
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=100, ge=1, le=1000)

    @model_validator(mode="after")
    def ranges_must_not_overlap(self) -> Self:
        if self.current.start <= self.baseline.end and self.baseline.start <= self.current.end:
            raise ValueError("current and baseline ranges must not overlap")
        return self


class DrillDownRequest(BaseModel):
    metric: str
    dimension: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    current: TimeRange
    baseline: TimeRange | None = None
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def ranges_must_not_overlap(self) -> Self:
        if (
            self.baseline
            and self.current.start <= self.baseline.end
            and self.baseline.start <= self.current.end
        ):
            raise ValueError("current and baseline ranges must not overlap")
        return self


class MetricContext(BaseModel):
    id: str
    name: str
    definition: str
    formula: str
    unit: str
    dataset: str
    time_field: str
    dimensions: list[str]
    # Defaults keep analysis records written before catalog governance readable.
    owner: str = "unknown"
    version: str = "0.0.0"
    status: Literal["active", "deprecated"] = "active"
    deprecated_since: int | None = None
    replacement_metric_id: str | None = None


class Evidence(BaseModel):
    catalog_hash: str
    sql: str
    parameters: list[Any]
    source_relation: str
    row_count: int
    elapsed_ms: float
    evidence_hash: str


class QueryResponse(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    query_id: str
    kind: Literal["query", "compare", "drill_down"]
    generated_at: datetime
    data: list[dict[str, Any]]
    metric_context: list[MetricContext]
    evidence: Evidence


class ProviderHealthResponse(BaseModel):
    configured: bool
    status: Literal["ok", "unconfigured", "disabled", "unavailable", "rejected", "unknown"]
    provider_id: str | None = None
    model_id: str | None = None
    model_version: str | None = None
    model_available: bool | None = None
    checked_at: datetime | None = None
    duration_ms: float | None = None
    reason: str | None = None
    governance: dict[str, Any] | None = None
    rollout: dict[str, Any] | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "not_ready"]
    catalog_hash: str
    database: Literal["ok", "unconfigured", "unavailable"]
    provider: ProviderHealthResponse | None = None
