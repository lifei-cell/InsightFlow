from pathlib import Path

import pytest

from insightflow_agent.evaluation import (
    DEFAULT_PUBLIC_CASES,
    EvaluationSuiteError,
    evaluate_agent,
    load_suite,
)
from insightflow_agent.evaluation_metrics import SuiteScorecard, suite_quality_passes
from insightflow_agent.evaluation_telemetry import LLMEvaluationTelemetry
from insightflow_agent.models import IntentResolution
from insightflow_agent.pricing import load_model_pricing


def test_public_suite_has_explicit_visibility_and_quality_sample():
    suite = load_suite(DEFAULT_PUBLIC_CASES, "public")

    assert suite.visibility == "public"
    assert len(suite.cases) == 110
    assert len(suite.sha256) == 64
    assert sum(len(case.get("expected_facts", [])) for case in suite.cases) == 19
    assert sum("adversarial" in case["tags"] for case in suite.cases) == 22
    assert sum("multi_turn" in case["tags"] for case in suite.cases) == 48
    assert sum(case["expected"]["status"] == "needs_clarification" for case in suite.cases) == 11


def test_suite_visibility_cannot_be_mixed(artifact_dir: Path):
    path = artifact_dir / "hidden.yaml"
    path.write_text(
        "version: 1\nvisibility: public\ncases:\n  - id: X01\n    question: test\n",
        encoding="utf-8",
    )

    with pytest.raises(EvaluationSuiteError, match="visibility=private"):
        load_suite(path, "private")


def test_scorecard_reports_core_cohorts_and_clarification_separately():
    scorecard = SuiteScorecard()
    for kind in ("query", "compare", "root_cause"):
        for cohort in ("adversarial", "multi_turn"):
            scorecard.observe(
                {
                    "expected": {"status": "completed", "intent": {"kind": kind}},
                    "tags": [cohort],
                },
                intent_correct=True,
                fact_correct=1,
                fact_total=1,
                actual_status="completed",
                clarification_code_correct=False,
            )
    scorecard.observe(
        {
            "expected": {
                "status": "needs_clarification",
                "clarification_code": "metric_missing",
            },
            "tags": ["adversarial"],
        },
        intent_correct=True,
        fact_correct=0,
        fact_total=0,
        actual_status="needs_clarification",
        clarification_code_correct=True,
    )
    report = {"cases": 7, "quality": scorecard.report()}
    gates = suite_quality_passes(
        report,
        intent_threshold=0.9,
        fact_threshold=1.0,
        clarification_threshold=0.9,
        minimum_cases=7,
        require_all_segments=True,
    )

    assert all(gates.values())
    assert report["quality"]["clarification"]["recall"]["accuracy"] == 1.0
    assert report["quality"]["core_intents"]["root_cause"]["accuracy"] == 1.0


def test_public_private_question_overlap_is_rejected(artifact_dir: Path):
    body = """version: 2
visibility: {visibility}
cases:
  - id: {case_id}
    question: Duplicate Question
    expected: {{status: completed, intent: {{kind: query}}}}
"""
    public = artifact_dir / "public.yaml"
    private = artifact_dir / "private.yaml"
    public.write_text(body.format(visibility="public", case_id="P1"), encoding="utf-8")
    private.write_text(body.format(visibility="private", case_id="H1"), encoding="utf-8")

    with pytest.raises(EvaluationSuiteError, match="duplicate questions"):
        evaluate_agent("postgresql://unused", public_cases=public, private_cases=private)


def test_llm_telemetry_reports_latency_fallback_tokens_and_estimated_cost():
    telemetry = LLMEvaluationTelemetry()
    telemetry.observe(
        IntentResolution(
            selected_provider_id="llm",
            duration_ms=100,
            input_tokens=1_000_000,
            cached_input_tokens=200_000,
            output_tokens=100_000,
            total_tokens=1_100_000,
        )
    )
    telemetry.observe(IntentResolution(fallback=True, fallback_reason="provider_timeout"))

    report = telemetry.report(2, load_model_pricing("gpt-5-mini"))

    assert report["selected_calls"] == 1
    assert report["fallback_rate"] == 0.5
    assert report["latency_ms"] == {"mean": 100.0, "p95": 100, "max": 100}
    assert report["tokens"]["total"] == 1_100_000
    assert report["estimated_cost"]["amount"] == 0.405
    assert report["estimated_cost"]["pricing"]["pricing_tier"] is None
