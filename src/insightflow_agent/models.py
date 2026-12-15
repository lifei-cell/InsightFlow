from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from insightflow_query.models import QueryResponse, SemanticFilter, SortSpec, TimeRange


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentRequest(StrictModel):
    question: str = Field(min_length=2, max_length=2000)
    as_of: date | None = None
    session_id: UUID | None = None


class RuntimeVersions(StrictModel):
    prompt_id: str
    prompt_version: str
    prompt_hash: str = Field(min_length=64, max_length=64)
    model_id: str
    model_version: str
    parser_version: str
    planner_version: str
    answer_version: str
    catalog_version: str
    catalog_hash: str = Field(min_length=64, max_length=64)
    intent_provider_id: str = "rules"


class ConversationContext(StrictModel):
    source_analysis_ids: list[str] = Field(default_factory=list, max_length=10)
    inherited: bool = False


class IntentResolution(StrictModel):
    requested_provider_id: str = "rules"
    selected_provider_id: Literal["llm", "rules"] = "rules"
    model_id: str = "deterministic-rules-engine"
    model_version: str = "1.0.0"
    attempts: int = Field(default=0, ge=0, le=10)
    duration_ms: float = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    provider_request_id: str | None = Field(default=None, max_length=512)
    client_request_id: str | None = Field(default=None, max_length=512)
    rate_limits: dict[str, str] = Field(default_factory=dict)
    fallback: bool = False
    fallback_reason: str | None = Field(default=None, max_length=100)


type ClarificationCode = Literal[
    "metric_missing",
    "metric_ambiguous",
    "time_missing",
    "time_ambiguous",
    "unsupported_dimension",
]


class Clarification(StrictModel):
    code: ClarificationCode
    message: str
    options: list[str] = Field(default_factory=list, max_length=20)


class AnalysisIntent(StrictModel):
    kind: Literal["query", "compare", "root_cause"]
    metric_ids: list[str] = Field(min_length=1, max_length=5)
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    current: TimeRange
    baseline: TimeRange | None = None
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    change_direction: Literal["increase", "decrease", "absolute"] = "absolute"
    sort_direction: Literal["asc", "desc"] = "desc"

    @model_validator(mode="after")
    def comparison_requires_baseline(self) -> Self:
        if self.kind in {"compare", "root_cause"} and self.baseline is None:
            raise ValueError(f"{self.kind} intent requires a baseline period")
        return self


class FilterBinding(StrictModel):
    dimension: str
    source_step_id: str
    source_field: str
    row_index: int = Field(default=0, ge=0, le=99)


class QueryStep(StrictModel):
    operation: Literal["query"] = "query"
    step_id: str
    purpose: str
    metrics: list[str] = Field(min_length=1, max_length=5)
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    time_range: TimeRange
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=20, ge=1, le=100)


class CompareStep(StrictModel):
    operation: Literal["compare"] = "compare"
    step_id: str
    purpose: str
    metric: str
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    current: TimeRange
    baseline: TimeRange
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    filter_bindings: list[FilterBinding] = Field(default_factory=list, max_length=5)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=20, ge=1, le=100)


class DrillDownStep(StrictModel):
    operation: Literal["drill_down"] = "drill_down"
    step_id: str
    purpose: str
    metric: str
    dimension: str
    current: TimeRange
    baseline: TimeRange
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=10)
    filter_bindings: list[FilterBinding] = Field(default_factory=list, max_length=5)
    order_by: list[SortSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=20, ge=1, le=100)


AnalysisStep = Annotated[QueryStep | CompareStep | DrillDownStep, Field(discriminator="operation")]


class AnalysisPlan(StrictModel):
    plan_version: int = 1
    intent: AnalysisIntent
    steps: list[AnalysisStep] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def step_ids_are_unique(self) -> Self:
        step_ids = [step.step_id for step in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("analysis plan step ids must be unique")
        return self


class ExecutedStep(StrictModel):
    step_id: str
    operation: Literal["query", "compare", "drill_down"]
    resolved_request: dict[str, Any]
    response: QueryResponse


class EvidenceReference(StrictModel):
    evidence_id: str
    step_id: str
    query_id: str
    evidence_hash: str
    catalog_hash: str
    metric_ids: list[str]
    row_count: int


class NumericClaim(StrictModel):
    claim_id: str
    metric_id: str
    label: str
    value: int | float | Decimal
    unit: str
    source_field: str
    selector: dict[str, str | int | float] = Field(default_factory=dict)
    evidence_id: str

    @field_validator("value", mode="before")
    @classmethod
    def restore_decimal(cls, value: Any) -> Any:
        # JSON mode writes Decimal as a string; the union may otherwise parse it as float.
        if isinstance(value, str):
            try:
                return Decimal(value)
            except InvalidOperation as exc:
                raise ValueError("numeric claim value must be numeric") from exc
        return value


class GroundedFinding(StrictModel):
    text: str
    claim_ids: list[str] = Field(default_factory=list)


class AgentAnswer(StrictModel):
    summary: str
    summary_claim_ids: list[str] = Field(default_factory=list)
    findings: list[GroundedFinding] = Field(default_factory=list)
    claims: list[NumericClaim] = Field(default_factory=list)


class AgentResponse(StrictModel):
    analysis_id: str
    session_id: UUID
    duration_ms: float = Field(ge=0)
    status: Literal["completed", "needs_clarification"]
    question: str
    intent: AnalysisIntent | None = None
    plan: AnalysisPlan | None = None
    answer: AgentAnswer | None = None
    clarification: Clarification | None = None
    context: ConversationContext = Field(default_factory=ConversationContext)
    intent_resolution: IntentResolution = Field(default_factory=IntentResolution)
    versions: RuntimeVersions
    traces: list[ExecutedStep] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_grounding(self) -> Self:
        if self.status == "needs_clarification":
            if self.clarification is None or any((self.plan, self.answer, self.traces, self.evidence)):
                raise ValueError("clarification response must not contain execution results")
            return self
        if self.intent is None or self.plan is None or self.answer is None or self.clarification is not None:
            raise ValueError("completed response requires intent, plan and answer")
        evidence_ids = {item.evidence_id for item in self.evidence}
        if len(evidence_ids) != len(self.evidence):
            raise ValueError("evidence ids must be unique")
        claim_ids = {claim.claim_id for claim in self.answer.claims}
        if len(claim_ids) != len(self.answer.claims):
            raise ValueError("claim ids must be unique")
        if any(claim.evidence_id not in evidence_ids for claim in self.answer.claims):
            raise ValueError("every numeric claim must reference query evidence")
        referenced_claims = set(self.answer.summary_claim_ids)
        for finding in self.answer.findings:
            referenced_claims.update(finding.claim_ids)
        if not referenced_claims <= claim_ids:
            raise ValueError("answer text references an unknown numeric claim")
        if claim_ids != referenced_claims:
            raise ValueError("every numeric claim must be referenced by answer text")
        traces_by_step = {trace.step_id: trace for trace in self.traces}
        evidence_by_id = {item.evidence_id: item for item in self.evidence}
        if len(traces_by_step) != len(self.traces):
            raise ValueError("executed step ids must be unique")
        if {item.step_id for item in self.evidence} != set(traces_by_step):
            raise ValueError("each executed step must have exactly one evidence reference")
        for item in self.evidence:
            trace = traces_by_step[item.step_id]
            if (
                item.query_id != trace.response.query_id
                or item.evidence_hash != trace.response.evidence.evidence_hash
            ):
                raise ValueError("evidence reference does not match its executed query")
        for claim in self.answer.claims:
            item = evidence_by_id[claim.evidence_id]
            rows = traces_by_step[item.step_id].response.data
            matching = [
                row
                for row in rows
                if all(str(row.get(field)) == str(value) for field, value in claim.selector.items())
            ]
            if not matching or claim.source_field not in matching[0]:
                raise ValueError("numeric claim source row or field does not exist")
            try:
                source_value = Decimal(str(matching[0][claim.source_field]))
                claim_value = Decimal(str(claim.value))
            except InvalidOperation as exc:
                raise ValueError("numeric claim source value is not numeric") from exc
            if source_value != claim_value:
                raise ValueError("numeric claim value differs from query result")
        return self


class AnalysisRunRecord(StrictModel):
    analysis_id: str
    session_id: UUID
    tenant_id: UUID
    user_id: UUID
    turn_index: int = Field(ge=1)
    question: str
    status: Literal["completed", "needs_clarification"]
    duration_ms: float = Field(ge=0)
    response: AgentResponse
    versions: RuntimeVersions
    created_at: datetime
    expires_at: datetime
    source_job_id: UUID | None = None


class AnalysisRunPage(StrictModel):
    items: list[AnalysisRunRecord]
    next_cursor: str | None = None


class AnalysisRunSummary(StrictModel):
    analysis_id: str
    session_id: UUID
    turn_index: int
    question: str
    status: Literal["completed", "needs_clarification"]
    answer_summary: str | None = None
    model_id: str
    model_version: str
    evidence_count: int = Field(ge=0)
    duration_ms: float = Field(ge=0)
    created_at: datetime

    @classmethod
    def from_record(cls, record: AnalysisRunRecord) -> AnalysisRunSummary:
        answer = record.response.answer
        return cls(
            analysis_id=record.analysis_id,
            session_id=record.session_id,
            turn_index=record.turn_index,
            question=record.question,
            status=record.status,
            answer_summary=answer.summary if answer else None,
            model_id=record.versions.model_id,
            model_version=record.versions.model_version,
            evidence_count=len(record.response.evidence),
            duration_ms=record.duration_ms,
            created_at=record.created_at,
        )


class AnalysisHistoryPage(StrictModel):
    items: list[AnalysisRunSummary]
    next_cursor: str | None = None


class FeedbackRequest(StrictModel):
    rating: Literal[-1, 1]
    comment: str | None = Field(default=None, max_length=2000)
    correction: dict[str, Any] | None = None


class FeedbackRecord(StrictModel):
    feedback_id: UUID
    analysis_id: str
    tenant_id: UUID
    user_id: UUID
    idempotency_key: str
    rating: Literal[-1, 1]
    comment: str | None = None
    correction: dict[str, Any] | None = None
    created_at: datetime
    expires_at: datetime
