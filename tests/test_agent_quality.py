import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import yaml

from insightflow_agent.failure_attribution import classify_failure, failure_summary
from insightflow_agent.feedback_promotion import (
    FeedbackPromotionError,
    FeedbackSampleRow,
    build_feedback_suite,
    promote_feedback,
)
from insightflow_agent.intent_resolver import build_runtime_intent_resolver
from insightflow_agent.models import AgentRequest
from insightflow_agent.provider_matrix import select_provider_profile
from insightflow_agent.quality import main, shadow_evaluate
from insightflow_agent.regression import compare_evaluations
from insightflow_agent.rollout import CanaryIntentResolver
from insightflow_query.catalog import SemanticCatalog


def _report(*, model: str = "rules", accuracy: float = 1.0, failures=None, passed=True):
    return {
        "versions": {
            "model_id": model,
            "model_version": "1",
            "prompt_id": "intent",
            "prompt_version": "1",
            "prompt_hash": "a" * 64,
            "catalog_version": "1",
            "catalog_hash": "b" * 64,
            "parser_version": "1",
            "planner_version": "1",
            "answer_version": "1",
        },
        "metrics": {
            "intent_accuracy": accuracy,
            "numeric_fact_consistency": 1.0,
        },
        "gates": {"intent_accuracy": passed},
        "passed": passed,
        "splits": {
            "public": {
                "quality": {"core_intents": {"query": {"accuracy": accuracy}}},
                "failure_attribution": {
                    "failed_cases": sum((failures or {}).values()),
                    "by_category": failures or {},
                }
            }
        },
    }


def test_failure_attribution_is_stable_and_aggregated():
    assert classify_failure("status expected completed, got needs_clarification") == "status_mismatch"
    assert classify_failure("missing exact fact gmv.gmv") == "numeric_fact_mismatch"
    assert failure_summary(["status_mismatch", "status_mismatch"], 1) == {
        "failed_cases": 1,
        "by_category": {"status_mismatch": 2},
    }


def test_regression_conclusion_tracks_versions_metrics_and_failures():
    baseline = _report()
    candidate = _report(model="gpt-next", accuracy=0.99, failures={"status_mismatch": 1})

    report = compare_evaluations(baseline, candidate)

    assert report["verdict"] == "hold"
    assert report["changed_components"] == ["model"]
    assert report["metric_deltas"]["intent_accuracy"] == -0.01
    assert report["failure_category_delta"] == {"status_mismatch": 1}


def test_regression_allows_changed_prompt_when_quality_does_not_drop():
    baseline = _report()
    candidate = _report()
    candidate["versions"]["prompt_hash"] = "c" * 64

    report = compare_evaluations(baseline, candidate)

    assert report["verdict"] == "promote"
    assert report["changed_components"] == ["prompt"]


def test_regression_blocks_segment_drop_even_if_top_level_metric_is_unchanged():
    baseline = _report()
    candidate = _report()
    candidate["splits"]["public"]["quality"]["core_intents"]["query"]["accuracy"] = 0.95

    report = compare_evaluations(baseline, candidate)

    assert report["verdict"] == "hold"
    assert report["segment_deltas"]["public.core_intents.query"] == -0.05


def test_feedback_corrections_become_private_deduplicated_cases(artifact_dir: Path):
    feedback_id = UUID("10000000-0000-0000-0000-000000000001")
    correction = {
        "evaluation_case": {
            "expected": {
                "status": "completed",
                "intent": {"kind": "query", "metric_ids": ["gmv"]},
            },
            "tags": ["production_failure"],
        }
    }
    rows = [
        FeedbackSampleRow(feedback_id, "查询 2026 年 GMV", correction, datetime.now(UTC)),
        FeedbackSampleRow(
            UUID("10000000-0000-0000-0000-000000000002"),
            "查询 2026 年 GMV",
            correction,
            datetime.now(UTC),
        ),
    ]
    suite = build_feedback_suite(rows)

    assert suite["visibility"] == "private"
    assert suite["source"] == {"kind": "agent_feedback", "selected": 1, "rejected": 1}
    assert suite["cases"][0]["tags"] == ["feedback", "production_failure"]

    class Source:
        def candidates(self, tenant_id, limit):
            return rows

    output = artifact_dir / "feedback.yaml"
    result = promote_feedback(Source(), feedback_id, output)
    assert result["selected"] == 1
    assert yaml.safe_load(output.read_text(encoding="utf-8"))["cases"][0]["question"]
    with pytest.raises(FeedbackPromotionError, match="already exists"):
        promote_feedback(Source(), feedback_id, output)


def test_canary_routing_is_session_sticky_and_observable():
    class Resolver:
        def __init__(self, name):
            self.name = name
            self.parser = SimpleNamespace()
            self.provider = None
            self.unavailable_reason = None
            self.requested_provider_id = name

        def resolve(self, request, context=None):
            return self.name

    primary = Resolver("primary")
    candidate = Resolver("candidate")
    resolver = CanaryIntentResolver(primary, candidate, 100, salt="release-1")
    request = AgentRequest(
        question="查询 GMV",
        session_id=UUID("20000000-0000-0000-0000-000000000001"),
    )

    assert resolver.resolve(request) == "candidate"
    assert resolver.resolve(request) == "candidate"
    assert resolver.rollout_snapshot()["strategy"] == "stable_hash"


def test_runtime_canary_requires_matching_promoted_shadow_report(artifact_dir: Path, monkeypatch):
    profile = select_provider_profile("deepseek-v4-flash-0731")
    approval = artifact_dir / "shadow.json"
    approval.write_text(
        json.dumps(
            {
                "candidate_profile": profile.profile_id,
                "candidate": {
                    "versions": {
                        "model_id": profile.model_id,
                        "model_version": profile.model_version,
                        "prompt_hash": profile.prompt_sha256,
                    }
                },
                "regression": {"verdict": "promote"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("INSIGHTFLOW_LLM_PROVIDER", "rules")
    monkeypatch.setenv("INSIGHTFLOW_LLM_CANARY_PROFILE", profile.profile_id)
    monkeypatch.setenv("INSIGHTFLOW_LLM_CANARY_PERCENT", "10")
    monkeypatch.setenv("INSIGHTFLOW_LLM_CANARY_APPROVAL", str(approval))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    resolver = build_runtime_intent_resolver(SemanticCatalog.load())

    assert isinstance(resolver, CanaryIntentResolver)
    assert resolver.rollout_snapshot()["percentage"] == 10

    approval.write_text('{"regression":{"verdict":"hold"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        build_runtime_intent_resolver(SemanticCatalog.load())


def test_quality_compare_cli_writes_machine_readable_conclusion(artifact_dir: Path):
    baseline = artifact_dir / "baseline.json"
    candidate = artifact_dir / "candidate.json"
    output = artifact_dir / "conclusion.json"
    baseline.write_text(json.dumps(_report()), encoding="utf-8")
    candidate.write_text(json.dumps(_report()), encoding="utf-8")

    result = main(
        [
            "compare",
            "--baseline",
            str(baseline),
            "--candidate",
            str(candidate),
            "--output",
            str(output),
        ]
    )

    assert result == 0
    assert '"verdict": "promote"' in output.read_text(encoding="utf-8")


def test_shadow_evaluation_runs_baseline_and_candidate_on_same_suite(monkeypatch):
    calls = []

    def evaluate(*args, **kwargs):
        calls.append(kwargs)
        model = kwargs.get("matrix_profile_id") or "rules"
        return _report(model=model)

    monkeypatch.setattr("insightflow_agent.quality.evaluate_agent", evaluate)

    report = shadow_evaluate(
        dsn="postgresql://unused",
        baseline_profile="rules",
        candidate_profile="candidate-v2",
    )

    assert len(calls) == 2
    assert calls[0]["public_cases"] == calls[1]["public_cases"]
    assert calls[0]["matrix_profile_id"] is None
    assert calls[1]["matrix_profile_id"] == "candidate-v2"
    assert report["regression"]["changed_components"] == ["model"]
