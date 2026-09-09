from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from insightflow_query.models import MetricContext, TimeRange

from .models import (
    AgentAnswer,
    AnalysisIntent,
    AnalysisRunSummary,
    EvidenceReference,
    RuntimeVersions,
    StrictModel,
)


class FavoriteRequest(StrictModel):
    note: str | None = Field(default=None, max_length=500)


class FavoriteRecord(StrictModel):
    analysis_id: str
    tenant_id: UUID
    user_id: UUID
    note: str | None = None
    created_at: datetime


class FavoriteView(StrictModel):
    favorite: FavoriteRecord
    run: AnalysisRunSummary


class FavoritePage(StrictModel):
    items: list[FavoriteView]


class ShareRequest(StrictModel):
    expires_days: int = Field(default=7, ge=1, le=30)


class SharedAnalysis(StrictModel):
    share_id: UUID
    analysis_id: str
    question: str
    status: Literal["completed", "needs_clarification"]
    intent: AnalysisIntent | None = None
    answer: AgentAnswer | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)
    versions: RuntimeVersions
    created_at: datetime
    expires_at: datetime


class ShareCreated(StrictModel):
    share_id: UUID
    token: str = Field(min_length=32, max_length=128)
    expires_at: datetime


class ShareResolveRequest(StrictModel):
    token: str = Field(min_length=32, max_length=128)


class MetricExplanation(StrictModel):
    metric: MetricContext
    timezone: str
    catalog_version: str
    catalog_hash: str


class AnomalySubscriptionRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    metric_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    direction: Literal["increase", "decrease", "absolute"] = "absolute"
    threshold_percent: float = Field(ge=0, le=1000)
    interval_hours: int = Field(default=24, ge=1, le=720)


class AnomalySubscriptionRecord(StrictModel):
    subscription_id: UUID
    tenant_id: UUID
    user_id: UUID
    name: str
    metric_id: str
    direction: Literal["increase", "decrease", "absolute"]
    threshold_percent: float
    interval_hours: int
    active: bool = True
    next_check_at: datetime
    last_checked_at: datetime | None = None
    created_at: datetime


class AnomalyCheckResult(StrictModel):
    event_id: UUID | None = None
    subscription_id: UUID
    metric_id: str
    current: TimeRange
    baseline: TimeRange
    current_value: float
    baseline_value: float
    change_percent: float
    triggered: bool
    checked_at: datetime


class AnomalyEventPage(StrictModel):
    items: list[AnomalyCheckResult]
