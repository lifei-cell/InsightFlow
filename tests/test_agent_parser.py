from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from insightflow_agent.models import AgentRequest, AnalysisIntent, Clarification
from insightflow_agent.parser import NaturalLanguageIntentParser
from insightflow_query.catalog import SemanticCatalog


@pytest.fixture(scope="module")
def parser():
    return NaturalLanguageIntentParser(SemanticCatalog.load())


def test_agent_intent_golden_cases(parser):
    cases = yaml.safe_load(Path("evals/agent_intent_cases.yaml").read_text(encoding="utf-8"))["cases"]
    for case in cases:
        request = AgentRequest(question=case["question"], as_of=case.get("as_of"))
        result = parser.parse(request)
        assert isinstance(result, AnalysisIntent), case["id"]
        expected = case["expected"]
        assert result.kind == expected["kind"], case["id"]
        assert result.metric_ids == expected["metrics"], case["id"]
        if "dimensions" in expected:
            assert result.dimensions == expected["dimensions"], case["id"]
        if "filters" in expected:
            assert {item.dimension: item.value for item in result.filters} == expected["filters"], case["id"]
        for field in ("current_start", "current_end", "baseline_start"):
            if field not in expected:
                continue
            period_name, boundary = field.split("_", 1)
            period = getattr(result, period_name)
            assert period is not None
            assert getattr(period, boundary) == expected[field], case["id"]
        if "sort_direction" in expected:
            assert result.sort_direction == expected["sort_direction"], case["id"]
        if "change_direction" in expected:
            assert result.change_direction == expected["change_direction"], case["id"]


@pytest.mark.parametrize(
    ("question", "code"),
    [
        ("分析2026年8月数据", "metric_missing"),
        ("看看毛利", "time_missing"),
        ("8月毛利", "time_ambiguous"),
        ("2026年8月毛利和GMV为什么下降", "metric_ambiguous"),
        ("2026年7月和8月GMV", "time_ambiguous"),
        ("2026年8月各设备毛利", "unsupported_dimension"),
    ],
)
def test_ambiguous_questions_request_clarification(parser, question, code):
    result = parser.parse(AgentRequest(question=question))
    assert isinstance(result, Clarification)
    assert result.code == code


def test_relative_month_uses_explicit_as_of(parser):
    result = parser.parse(AgentRequest(question="本月GMV", as_of=date(2026, 9, 7)))
    assert isinstance(result, AnalysisIntent)
    assert result.current.start == date(2026, 9, 1)
    assert result.current.end == date(2026, 9, 30)


def test_year_over_year_and_explicit_date_range(parser):
    comparison = parser.parse(AgentRequest(question="2026年8月毛利同比变化"))
    date_range = parser.parse(AgentRequest(question="2026-08-01 到 2026-08-15 GMV"))

    assert isinstance(comparison, AnalysisIntent)
    assert comparison.baseline.start == date(2025, 8, 1)
    assert comparison.baseline.end == date(2025, 8, 31)
    assert isinstance(date_range, AnalysisIntent)
    assert date_range.current.start == date(2026, 8, 1)
    assert date_range.current.end == date(2026, 8, 15)
