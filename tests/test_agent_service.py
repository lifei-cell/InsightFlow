from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from insightflow_agent.models import AgentRequest, AgentResponse, FeedbackRequest
from insightflow_agent.parser import NaturalLanguageIntentParser
from insightflow_agent.planner import ControlledAnalysisPlanner
from insightflow_agent.service import ControlledAgentService
from insightflow_query.catalog import SemanticCatalog
from insightflow_query.models import Evidence, QueryResponse


class RecordingQueryService:
    def __init__(self, catalog):
        self.catalog = catalog
        self.calls = []

    def query(self, request):
        self.calls.append(("query", request))
        row = {dimension: "华东" for dimension in request.dimensions}
        row.update({metric: Decimal("100.00") for metric in request.metrics})
        return self._response("query", request.metrics, [row])

    def compare(self, request):
        self.calls.append(("compare", request))
        row = {dimension: "华东" for dimension in request.dimensions}
        row.update(self._comparison_values(request.metric))
        return self._response("compare", [request.metric], [row])

    def drill_down(self, request):
        self.calls.append(("drill_down", request))
        values = {"region": "华东", "category": "美妆", "channel": "Douyin"}
        row = {request.dimension: values[request.dimension], **self._comparison_values(request.metric)}
        return self._response("drill_down", [request.metric], [row])

    @staticmethod
    def _comparison_values(metric="gross_profit"):
        if metric == "discount_rate":
            return {
                "baseline_value": Decimal("0.10"),
                "current_value": Decimal("0.20"),
                "change": Decimal("0.10"),
                "absolute_change": Decimal("0.10"),
                "change_rate": Decimal("1.00"),
            }
        if metric == "gross_margin":
            return {
                "baseline_value": Decimal("0.40"),
                "current_value": Decimal("0.30"),
                "change": Decimal("-0.10"),
                "absolute_change": Decimal("0.10"),
                "change_rate": Decimal("-0.25"),
            }
        return {
            "baseline_value": Decimal("120.00"),
            "current_value": Decimal("100.00"),
            "change": Decimal("-20.00"),
            "absolute_change": Decimal("20.00"),
            "change_rate": Decimal("-0.1667"),
        }

    def _response(self, kind, metrics, rows):
        index = len(self.calls)
        return QueryResponse(
            query_id=f"query-{index}",
            kind=kind,
            generated_at=datetime.now(UTC),
            data=rows,
            metric_context=[self.catalog.context(metric) for metric in metrics],
            evidence=Evidence(
                catalog_hash=self.catalog.hash,
                sql="WITH compiled AS (SELECT 1) SELECT * FROM compiled",
                parameters=[],
                source_relation="analytics.order_item_metrics",
                row_count=len(rows),
                elapsed_ms=1.0,
                evidence_hash=str(index) * 64,
            ),
        )


def agent_service():
    catalog = SemanticCatalog.load()
    query = RecordingQueryService(catalog)
    return ControlledAgentService(
        NaturalLanguageIntentParser(catalog), ControlledAnalysisPlanner(catalog), query
    ), query


def test_root_cause_plan_resolves_dynamic_filter_chain():
    service, query = agent_service()

    response = service.analyze(AgentRequest(question="2026年8月毛利为什么下降"))

    assert response.status == "completed"
    assert [trace.operation for trace in response.traces] == [
        "compare",
        "drill_down",
        "drill_down",
        "drill_down",
        "compare",
        "compare",
    ]
    category_request = query.calls[2][1]
    channel_request = query.calls[3][1]
    assert [(item.dimension, item.value) for item in category_request.filters] == [("region", "华东")]
    assert [(item.dimension, item.value) for item in channel_request.filters] == [
        ("region", "华东"),
        ("category", "美妆"),
    ]
    assert "2026-08 → 华东 → 美妆 → Douyin → 促销折扣率上升 → 毛利率下降" in response.answer.summary
    assert len(response.evidence) == 6


def test_every_numeric_claim_is_linked_to_executed_query_evidence():
    service, _ = agent_service()
    response = service.analyze(AgentRequest(question="对比2026年7月和8月各区域毛利"))

    evidence_ids = {item.evidence_id for item in response.evidence}
    claim_ids = {claim.claim_id for claim in response.answer.claims}
    assert evidence_ids
    assert all(claim.evidence_id in evidence_ids for claim in response.answer.claims)
    assert set(response.answer.summary_claim_ids) <= claim_ids
    assert all(trace.response.evidence.sql.startswith(("SELECT", "WITH")) for trace in response.traces)


def test_clarification_does_not_execute_queries():
    service, query = agent_service()

    response = service.analyze(AgentRequest(question="分析2026年8月数据"))

    assert response.status == "needs_clarification"
    assert response.clarification.code == "metric_missing"
    assert response.plan is response.answer is None
    assert response.traces == []
    assert query.calls == []


def test_query_answer_exposes_typed_plan_and_grounded_claims():
    service, _ = agent_service()

    response = service.analyze(AgentRequest(question="2026年8月GMV和收入是多少"))

    assert response.plan.plan_version == 1
    assert response.plan.steps[0].operation == "query"
    assert {claim.metric_id for claim in response.answer.claims} == {"gmv", "revenue"}


def test_response_contract_rejects_claim_not_matching_query_result():
    service, _ = agent_service()
    response = service.analyze(AgentRequest(question="2026年8月GMV是多少"))
    payload = response.model_dump()
    legacy_payload = dict(payload)
    legacy_payload.pop("intent_resolution")
    assert AgentResponse.model_validate(legacy_payload).intent_resolution.selected_provider_id == "rules"
    payload["answer"]["claims"][0]["value"] = Decimal("999.00")

    with pytest.raises(ValidationError, match="differs from query result"):
        AgentResponse.model_validate(payload)


def test_session_context_runs_feedback_and_versions_are_recorded():
    service, _ = agent_service()
    session_id = uuid4()
    first = service.analyze(
        AgentRequest(question="2026年8月GMV是多少", session_id=session_id)
    )
    followup = service.analyze(AgentRequest(question="那7月呢", session_id=session_id))

    assert followup.intent.metric_ids == ["gmv"]
    assert followup.intent.current.start.isoformat() == "2026-07-01"
    assert followup.context.inherited is True
    assert followup.context.source_analysis_ids == [first.analysis_id]
    assert followup.versions.catalog_hash == service.parser.catalog.hash
    assert len(followup.versions.prompt_hash) == 64
    runs = service.store.list_runs(session_id)
    assert [run.turn_index for run in runs.items] == [2, 1]

    feedback = service.store.add_feedback(
        followup.analysis_id,
        FeedbackRequest(rating=1, comment="结果正确"),
        "feedback:test:001",
    )
    assert feedback.analysis_id == followup.analysis_id
