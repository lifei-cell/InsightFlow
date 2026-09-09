from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

import yaml

from insightflow_data.config import ROOT
from insightflow_query.catalog import SemanticCatalog
from insightflow_query.executor import PostgresExecutor
from insightflow_query.service import SemanticQueryService

from .evaluation_metrics import SuiteScorecard, suite_quality_passes
from .evaluation_telemetry import LLMEvaluationTelemetry
from .failure_attribution import failure_categories, failure_summary
from .intent_resolver import DEFAULT_PROMPT_PATH, HybridIntentResolver, build_intent_resolver
from .models import AgentRequest, AgentResponse, NumericClaim
from .planner import ControlledAnalysisPlanner
from .pricing import ModelPricing, load_model_pricing
from .provider_matrix import (
    DEFAULT_PROVIDER_MATRIX,
    ProviderRegressionProfile,
    select_provider_profile,
)
from .service import ControlledAgentService
from .store_memory import InMemoryAgentRunStore

DEFAULT_PUBLIC_CASES = ROOT / "evals" / "public" / "agent_nl.yaml"


class EvaluationSuiteError(ValueError):
    """Raised when public/private suite boundaries or contracts are invalid."""


@dataclass(frozen=True)
class LoadedSuite:
    visibility: Literal["public", "private"]
    version: int
    path: Path
    sha256: str
    cases: list[dict[str, Any]]


def load_suite(path: Path, expected_visibility: Literal["public", "private"]) -> LoadedSuite:
    raw = path.read_bytes()
    payload = yaml.safe_load(raw)
    if payload.get("visibility") != expected_visibility:
        raise EvaluationSuiteError(f"suite {path} must declare visibility={expected_visibility}")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise EvaluationSuiteError(f"suite {path} must contain non-empty cases")
    ids = [case.get("id") for case in cases]
    if any(not case_id for case_id in ids) or len(ids) != len(set(ids)):
        raise EvaluationSuiteError(f"suite {path} case ids must be present and unique")
    questions = [str(case.get("question", "")).strip().casefold() for case in cases]
    if any(not question for question in questions) or len(questions) != len(set(questions)):
        raise EvaluationSuiteError(f"suite {path} questions must be present and unique")
    for case in cases:
        expected = case.get("expected", {})
        if expected.get("status") == "completed" and expected.get("intent", {}).get("kind") not in {
            "query",
            "compare",
            "root_cause",
        }:
            raise EvaluationSuiteError(f"suite {path} completed case must declare an intent kind")
        tags = case.get("tags", [])
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise EvaluationSuiteError(f"suite {path} case tags must be a string list")
    return LoadedSuite(
        visibility=expected_visibility,
        version=int(payload["version"]),
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        cases=cases,
    )


def _intent_errors(response: AgentResponse, expected: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if response.status != expected["status"]:
        return [f"status expected {expected['status']}, got {response.status}"]
    if response.status == "needs_clarification":
        actual_code = response.clarification.code if response.clarification else None
        if actual_code != expected.get("clarification_code"):
            errors.append(f"clarification expected {expected.get('clarification_code')}, got {actual_code}")
        return errors
    assert response.intent is not None
    actual = response.intent.model_dump(mode="json")
    for field, value in expected.get("intent", {}).items():
        if field in {"current_start", "current_end", "baseline_start", "baseline_end"}:
            period_name, boundary = field.split("_", 1)
            period = actual.get(period_name)
            actual_value = period.get(boundary) if period else None
        else:
            actual_value = actual.get(field)
        if actual_value != value:
            errors.append(f"intent {field} expected {value}, got {actual_value}")
    return errors


def _fact_matches(claim: NumericClaim, expected: dict[str, Any]) -> bool:
    if claim.metric_id != expected["metric_id"] or claim.source_field != expected["source_field"]:
        return False
    if claim.selector != expected.get("selector", {}):
        return False
    try:
        return Decimal(str(claim.value)) == Decimal(str(expected["value"]))
    except InvalidOperation:
        return False


def _evaluate_suite(
    suite: LoadedSuite,
    service: ControlledAgentService,
    expose_details: bool,
    pricing: ModelPricing | None,
    overall_telemetry: LLMEvaluationTelemetry,
) -> dict[str, Any]:
    scorecard = SuiteScorecard()
    telemetry = LLMEvaluationTelemetry()
    llm_selected = 0
    fallback_count = 0
    failed_case_categories: list[str] = []
    failed_cases = 0
    results: list[dict[str, Any]] = []
    for case in suite.cases:
        expected_facts = case.get("expected_facts", [])
        session_key = str(case.get("session", case["id"]))
        session_id = uuid5(NAMESPACE_URL, f"insightflow-eval:{suite.sha256}:{session_key}")
        try:
            response = service.analyze(
                AgentRequest(
                    question=case["question"],
                    as_of=case.get("as_of"),
                    session_id=session_id,
                )
            )
            telemetry.observe(response.intent_resolution)
            overall_telemetry.observe(response.intent_resolution)
            if response.intent_resolution.selected_provider_id == "llm":
                llm_selected += 1
            if response.intent_resolution.fallback:
                fallback_count += 1
            intent_errors = _intent_errors(response, case["expected"])
            claims = response.answer.claims if response.answer else []
            case_fact_errors: list[str] = []
            case_fact_correct = 0
            for expected_fact in expected_facts:
                if any(_fact_matches(claim, expected_fact) for claim in claims):
                    case_fact_correct += 1
                else:
                    case_fact_errors.append(
                        f"missing exact fact {expected_fact['metric_id']}.{expected_fact['source_field']}"
                    )
            scorecard.observe(
                case,
                intent_correct=not intent_errors,
                fact_correct=case_fact_correct,
                fact_total=len(expected_facts),
                actual_status=response.status,
                clarification_code_correct=(
                    case["expected"]["status"] == "needs_clarification" and not intent_errors
                ),
            )
            errors = intent_errors + case_fact_errors
            categories = failure_categories(errors)
            failed_case_categories.extend(categories)
            failed_cases += bool(errors)
            if expose_details:
                results.append(
                    {
                        "id": case["id"],
                        "status": "passed" if not errors else "failed",
                        "errors": errors,
                        "failure_categories": categories,
                    }
                )
        except Exception as exc:
            scorecard.observe(
                case,
                intent_correct=False,
                fact_correct=0,
                fact_total=len(expected_facts),
                actual_status=None,
                clarification_code_correct=False,
            )
            categories = failure_categories([str(exc)])
            failed_case_categories.extend(categories)
            failed_cases += 1
            if expose_details:
                results.append(
                    {
                        "id": case["id"],
                        "status": "failed",
                        "errors": [str(exc)],
                        "failure_categories": categories,
                    }
                )
    quality = scorecard.report()
    summary = {
        "suite_version": suite.version,
        "suite_hash": suite.sha256,
        "cases": len(suite.cases),
        "intent_correct": quality["intent_accuracy"]["correct"],
        "intent_total": quality["intent_accuracy"]["total"],
        "fact_correct": quality["numeric_fact_consistency"]["correct"],
        "fact_total": quality["numeric_fact_consistency"]["total"],
        "intent_accuracy": quality["intent_accuracy"]["accuracy"],
        "numeric_fact_consistency": quality["numeric_fact_consistency"]["accuracy"],
        "llm_selected": llm_selected,
        "fallback_count": fallback_count,
        "llm_metrics": telemetry.report(len(suite.cases), pricing),
        "quality": quality,
        "failure_attribution": failure_summary(
            failed_case_categories,
            failed_cases,
        ),
    }
    if expose_details:
        summary["results"] = results
    return summary


def evaluate_agent(
    dsn: str,
    public_cases: Path = DEFAULT_PUBLIC_CASES,
    private_cases: Path | None = None,
    intent_threshold: float = 0.90,
    fact_threshold: float = 1.0,
    timeout_ms: int = 5000,
    provider_name: str | None = None,
    require_llm: bool = False,
    intent_resolver: HybridIntentResolver | None = None,
    clarification_threshold: float = 0.90,
    minimum_cases_per_split: int = 100,
    require_all_segments: bool = True,
    matrix_profile_id: str | None = None,
    matrix_path: Path = DEFAULT_PROVIDER_MATRIX,
) -> dict[str, Any]:
    if (
        not 0 <= intent_threshold <= 1
        or not 0 <= fact_threshold <= 1
        or not 0 <= clarification_threshold <= 1
    ):
        raise EvaluationSuiteError("evaluation thresholds must be between 0 and 1")
    if minimum_cases_per_split < 1:
        raise EvaluationSuiteError("minimum_cases_per_split must be positive")
    public_suite = load_suite(public_cases, "public")
    suites = [public_suite]
    if private_cases is not None:
        if private_cases.resolve() == public_cases.resolve():
            raise EvaluationSuiteError("public and private suites must use different files")
        private_suite = load_suite(private_cases, "private")
        public_questions = {str(case["question"]).strip().casefold() for case in public_suite.cases}
        private_questions = {str(case["question"]).strip().casefold() for case in private_suite.cases}
        if overlap := public_questions & private_questions:
            raise EvaluationSuiteError(
                f"public and private suites contain {len(overlap)} duplicate questions"
            )
        suites.append(private_suite)
    catalog = SemanticCatalog.load()
    profile: ProviderRegressionProfile | None = (
        select_provider_profile(matrix_profile_id, matrix_path) if matrix_profile_id is not None else None
    )
    if profile is not None and intent_resolver is not None:
        raise EvaluationSuiteError("matrix profile cannot be combined with an injected resolver")
    if profile is not None and provider_name is not None and provider_name != profile.provider:
        raise EvaluationSuiteError("matrix profile provider conflicts with --provider")
    resolver = intent_resolver or build_intent_resolver(
        catalog,
        provider_name=profile.provider if profile is not None else provider_name,
        model_id=profile.model_id if profile is not None else None,
        model_version=profile.model_version if profile is not None else None,
        vendor_id=profile.vendor_id if profile is not None else None,
        prompt_path=profile.prompt_path if profile is not None else DEFAULT_PROMPT_PATH,
    )
    llm_required = require_llm or resolver.requested_provider_id != "rules"
    pricing_model_id = (
        profile.pricing_model_id
        if profile is not None
        else resolver.provider.model_id
        if resolver.provider is not None
        else None
    )
    pricing = load_model_pricing(pricing_model_id) if pricing_model_id is not None else None
    store = InMemoryAgentRunStore()
    service = ControlledAgentService(
        resolver.parser,
        ControlledAnalysisPlanner(catalog),
        SemanticQueryService(catalog, PostgresExecutor(dsn, timeout_ms)),
        store,
        resolver,
    )
    overall_telemetry = LLMEvaluationTelemetry()
    split_reports = {
        suite.visibility: _evaluate_suite(
            suite,
            service,
            expose_details=suite.visibility == "public",
            pricing=pricing,
            overall_telemetry=overall_telemetry,
        )
        for suite in suites
    }
    intent_correct = sum(report["intent_correct"] for report in split_reports.values())
    intent_total = sum(report["intent_total"] for report in split_reports.values())
    fact_correct = sum(report["fact_correct"] for report in split_reports.values())
    fact_total = sum(report["fact_total"] for report in split_reports.values())
    intent_accuracy = intent_correct / intent_total if intent_total else 0.0
    fact_consistency = fact_correct / fact_total if fact_total else 1.0
    split_gates = {
        visibility: suite_quality_passes(
            report,
            intent_threshold=intent_threshold,
            fact_threshold=fact_threshold,
            clarification_threshold=clarification_threshold,
            minimum_cases=minimum_cases_per_split,
            require_all_segments=require_all_segments,
        )
        for visibility, report in split_reports.items()
    }
    evaluated_cases = sum(report["cases"] for report in split_reports.values())
    llm_selected = sum(report["llm_selected"] for report in split_reports.values())
    fallback_count = sum(report["fallback_count"] for report in split_reports.values())
    report_versions = service.versions
    if resolver.provider is not None:
        report_versions = report_versions.model_copy(
            update={
                "model_id": resolver.provider.model_id,
                "model_version": resolver.provider.model_version,
                "intent_provider_id": resolver.provider.provider_id,
            }
        )
    if profile is not None:
        report_versions = report_versions.model_copy(
            update={
                "prompt_id": profile.prompt_id,
                "prompt_version": profile.prompt_version,
                "prompt_hash": profile.prompt_sha256,
            }
        )
    gates = {
        "minimum_suite_size": all(item["minimum_suite_size"] for item in split_gates.values()),
        "intent_accuracy": all(item["intent_accuracy"] for item in split_gates.values()),
        "core_intent_accuracy": all(item["core_intent_accuracy"] for item in split_gates.values()),
        "adversarial_core_intent_accuracy": all(
            item["adversarial_core_intent_accuracy"] for item in split_gates.values()
        ),
        "multi_turn_core_intent_accuracy": all(
            item["multi_turn_core_intent_accuracy"] for item in split_gates.values()
        ),
        "clarification_recall": all(item["clarification_recall"] for item in split_gates.values()),
        "numeric_fact_consistency": all(item["numeric_fact_consistency"] for item in split_gates.values()),
        "llm_provider_coverage": not llm_required or llm_selected == evaluated_cases,
    }
    return {
        "evaluation_version": 5,
        "versions": report_versions.model_dump(mode="json"),
        "provider": {
            "requested_provider_id": resolver.requested_provider_id,
            "llm_required": llm_required,
        },
        "regression_profile": (
            profile.report(pricing) if profile is not None and pricing is not None else None
        ),
        "thresholds": {
            "intent_accuracy": intent_threshold,
            "numeric_fact_consistency": fact_threshold,
            "clarification_recall": clarification_threshold,
            "minimum_cases_per_split": minimum_cases_per_split,
            "llm_required": llm_required,
        },
        "metrics": {
            "intent_accuracy": round(intent_accuracy, 6),
            "numeric_fact_consistency": round(fact_consistency, 6),
            "intent_correct": intent_correct,
            "intent_total": intent_total,
            "fact_correct": fact_correct,
            "fact_total": fact_total,
            "llm_selected": llm_selected,
            "fallback_count": fallback_count,
        },
        "llm_metrics": overall_telemetry.report(evaluated_cases, pricing),
        "gates": gates,
        "split_gates": split_gates,
        "passed": all(gates.values()),
        "splits": split_reports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insightflow-agent-eval")
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--public-cases", type=Path, default=DEFAULT_PUBLIC_CASES)
    parser.add_argument("--private-cases", type=Path)
    parser.add_argument("--intent-threshold", type=float, default=0.90)
    parser.add_argument("--fact-threshold", type=float, default=1.0)
    parser.add_argument("--clarification-threshold", type=float, default=0.90)
    parser.add_argument("--minimum-cases-per-split", type=int, default=100)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--provider", choices=("rules", "openai"))
    parser.add_argument("--matrix-profile")
    parser.add_argument("--matrix", type=Path, default=DEFAULT_PROVIDER_MATRIX)
    parser.add_argument("--require-llm", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = evaluate_agent(
        dsn=args.dsn,
        public_cases=args.public_cases,
        private_cases=args.private_cases,
        intent_threshold=args.intent_threshold,
        fact_threshold=args.fact_threshold,
        timeout_ms=args.timeout_ms,
        provider_name=args.provider,
        require_llm=args.require_llm,
        clarification_threshold=args.clarification_threshold,
        minimum_cases_per_split=args.minimum_cases_per_split,
        matrix_profile_id=args.matrix_profile,
        matrix_path=args.matrix,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
