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

from .intent_resolver import HybridIntentResolver, build_intent_resolver
from .models import AgentRequest, AgentResponse, NumericClaim
from .planner import ControlledAnalysisPlanner
from .service import ControlledAgentService
from .store import InMemoryAgentRunStore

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
        raise EvaluationSuiteError(
            f"suite {path} must declare visibility={expected_visibility}"
        )
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise EvaluationSuiteError(f"suite {path} must contain non-empty cases")
    ids = [case.get("id") for case in cases]
    if any(not case_id for case_id in ids) or len(ids) != len(set(ids)):
        raise EvaluationSuiteError(f"suite {path} case ids must be present and unique")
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
            errors.append(
                f"clarification expected {expected.get('clarification_code')}, got {actual_code}"
            )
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
    suite: LoadedSuite, service: ControlledAgentService, expose_details: bool
) -> dict[str, Any]:
    intent_total = 0
    intent_correct = 0
    fact_total = 0
    fact_correct = 0
    llm_selected = 0
    fallback_count = 0
    results: list[dict[str, Any]] = []
    for case in suite.cases:
        intent_total += 1
        expected_facts = case.get("expected_facts", [])
        fact_total += len(expected_facts)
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
            if response.intent_resolution.selected_provider_id == "llm":
                llm_selected += 1
            if response.intent_resolution.fallback:
                fallback_count += 1
            intent_errors = _intent_errors(response, case["expected"])
            if not intent_errors:
                intent_correct += 1
            claims = response.answer.claims if response.answer else []
            case_fact_errors: list[str] = []
            for expected_fact in expected_facts:
                if any(_fact_matches(claim, expected_fact) for claim in claims):
                    fact_correct += 1
                else:
                    case_fact_errors.append(
                        f"missing exact fact {expected_fact['metric_id']}.{expected_fact['source_field']}"
                    )
            if expose_details:
                results.append(
                    {
                        "id": case["id"],
                        "status": "passed" if not intent_errors and not case_fact_errors else "failed",
                        "errors": intent_errors + case_fact_errors,
                    }
                )
        except Exception as exc:
            if expose_details:
                results.append({"id": case["id"], "status": "failed", "errors": [str(exc)]})
    summary = {
        "suite_version": suite.version,
        "suite_hash": suite.sha256,
        "cases": len(suite.cases),
        "intent_correct": intent_correct,
        "intent_total": intent_total,
        "fact_correct": fact_correct,
        "fact_total": fact_total,
        "intent_accuracy": round(intent_correct / intent_total, 6) if intent_total else 0.0,
        "numeric_fact_consistency": (
            round(fact_correct / fact_total, 6) if fact_total else 1.0
        ),
        "llm_selected": llm_selected,
        "fallback_count": fallback_count,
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
) -> dict[str, Any]:
    if not 0 <= intent_threshold <= 1 or not 0 <= fact_threshold <= 1:
        raise EvaluationSuiteError("evaluation thresholds must be between 0 and 1")
    public_suite = load_suite(public_cases, "public")
    suites = [public_suite]
    if private_cases is not None:
        if private_cases.resolve() == public_cases.resolve():
            raise EvaluationSuiteError("public and private suites must use different files")
        suites.append(load_suite(private_cases, "private"))
    catalog = SemanticCatalog.load()
    resolver = intent_resolver or build_intent_resolver(catalog, provider_name=provider_name)
    llm_required = require_llm or resolver.requested_provider_id != "rules"
    store = InMemoryAgentRunStore()
    service = ControlledAgentService(
        resolver.parser,
        ControlledAnalysisPlanner(catalog),
        SemanticQueryService(catalog, PostgresExecutor(dsn, timeout_ms)),
        store,
        resolver,
    )
    split_reports = {
        suite.visibility: _evaluate_suite(suite, service, expose_details=suite.visibility == "public")
        for suite in suites
    }
    intent_correct = sum(report["intent_correct"] for report in split_reports.values())
    intent_total = sum(report["intent_total"] for report in split_reports.values())
    fact_correct = sum(report["fact_correct"] for report in split_reports.values())
    fact_total = sum(report["fact_total"] for report in split_reports.values())
    intent_accuracy = intent_correct / intent_total if intent_total else 0.0
    fact_consistency = fact_correct / fact_total if fact_total else 1.0
    split_quality = all(
        report["intent_accuracy"] >= intent_threshold
        and (
            report["fact_total"] == 0
            or report["numeric_fact_consistency"] >= fact_threshold
        )
        for report in split_reports.values()
    )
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
    gates = {
        "intent_accuracy": intent_accuracy >= intent_threshold,
        "numeric_fact_consistency": fact_total > 0 and fact_consistency >= fact_threshold,
        "each_split_quality": split_quality,
        "llm_provider_coverage": not llm_required or llm_selected == evaluated_cases,
    }
    return {
        "evaluation_version": 2,
        "versions": report_versions.model_dump(mode="json"),
        "provider": {
            "requested_provider_id": resolver.requested_provider_id,
            "llm_required": llm_required,
        },
        "thresholds": {
            "intent_accuracy": intent_threshold,
            "numeric_fact_consistency": fact_threshold,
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
        "gates": gates,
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
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--provider", choices=("rules", "openai"))
    parser.add_argument("--require-llm", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = evaluate_agent(
        args.dsn,
        args.public_cases,
        args.private_cases,
        args.intent_threshold,
        args.fact_threshold,
        args.timeout_ms,
        args.provider,
        args.require_llm,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
