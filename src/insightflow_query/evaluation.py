from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

import yaml

from insightflow_data.config import ROOT

from .catalog import SemanticCatalog
from .executor import PostgresExecutor
from .models import AnalysisRequest, CompareRequest, DrillDownRequest
from .service import SemanticQueryService

DEFAULT_CASES = ROOT / "evals" / "golden_cases.yaml"


def evaluate(dsn: str, cases_path: Path = DEFAULT_CASES, timeout_ms: int = 5000) -> dict:
    suite = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
    cases = suite["cases"]
    service = SemanticQueryService(SemanticCatalog.load(), PostgresExecutor(dsn, timeout_ms))
    results: list[dict] = []
    for case in cases:
        try:
            if case["kind"] == "query":
                response = service.query(AnalysisRequest.model_validate(case["request"]))
            elif case["kind"] == "compare":
                response = service.compare(CompareRequest.model_validate(case["request"]))
            else:
                response = service.drill_down(DrillDownRequest.model_validate(case["request"]))
            errors: list[str] = []
            if not response.data:
                errors.append("empty result")
            for field, expected in case.get("expected_first", {}).items():
                actual = response.data[0].get(field) if response.data else None
                if actual != expected:
                    errors.append(f"first row {field}: expected {expected}, got {actual}")
            results.append(
                {
                    "id": case["id"],
                    "status": "passed" if not errors else "failed",
                    "errors": errors,
                    "row_count": response.evidence.row_count,
                    "elapsed_ms": response.evidence.elapsed_ms,
                    "evidence_hash": response.evidence.evidence_hash,
                }
            )
        except Exception as exc:
            results.append({"id": case["id"], "status": "failed", "errors": [str(exc)]})
    timings = [result["elapsed_ms"] for result in results if "elapsed_ms" in result]
    passed = sum(result["status"] == "passed" for result in results)
    return {
        # Version 1 predates the explicit suite-version field.
        "suite_version": suite.get("version", 1),
        "catalog_hash": service.catalog.hash,
        "cases": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "latency_ms": {
            "mean": round(statistics.mean(timings), 3) if timings else None,
            "max": round(max(timings), 3) if timings else None,
        },
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insightflow-eval")
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = evaluate(args.dsn, args.cases, args.timeout_ms)
    rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
