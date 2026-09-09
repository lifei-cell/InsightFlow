from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from .evaluation import DEFAULT_PUBLIC_CASES, evaluate_agent
from .feedback_promotion import PostgresFeedbackSampleSource, promote_feedback
from .provider_matrix import DEFAULT_PROVIDER_MATRIX
from .regression import compare_evaluations


def shadow_evaluate(
    *,
    dsn: str,
    baseline_profile: str,
    candidate_profile: str,
    public_cases: Path = DEFAULT_PUBLIC_CASES,
    private_cases: Path | None = None,
    matrix_path: Path = DEFAULT_PROVIDER_MATRIX,
    minimum_cases_per_split: int = 100,
) -> dict[str, Any]:
    baseline = evaluate_agent(
        dsn,
        public_cases=public_cases,
        private_cases=private_cases,
        provider_name="rules" if baseline_profile == "rules" else None,
        matrix_profile_id=None if baseline_profile == "rules" else baseline_profile,
        matrix_path=matrix_path,
        minimum_cases_per_split=minimum_cases_per_split,
    )
    candidate = evaluate_agent(
        dsn,
        public_cases=public_cases,
        private_cases=private_cases,
        provider_name="rules" if candidate_profile == "rules" else None,
        matrix_profile_id=None if candidate_profile == "rules" else candidate_profile,
        matrix_path=matrix_path,
        minimum_cases_per_split=minimum_cases_per_split,
    )
    return {
        "shadow_evaluation_version": 1,
        "baseline_profile": baseline_profile,
        "candidate_profile": candidate_profile,
        "baseline": baseline,
        "candidate": candidate,
        "regression": compare_evaluations(baseline, candidate),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insightflow-agent-quality")
    subcommands = parser.add_subparsers(dest="command", required=True)

    promote = subcommands.add_parser("promote-feedback")
    promote.add_argument("--dsn", required=True)
    promote.add_argument("--tenant-id", type=UUID, required=True)
    promote.add_argument("--output", type=Path, required=True)
    promote.add_argument("--limit", type=int, default=1000)
    promote.add_argument("--replace", action="store_true")

    compare = subcommands.add_parser("compare")
    compare.add_argument("--baseline", type=Path, required=True)
    compare.add_argument("--candidate", type=Path, required=True)
    compare.add_argument("--output", type=Path)
    compare.add_argument("--maximum-metric-drop", type=float, default=0.0)

    shadow = subcommands.add_parser("shadow")
    shadow.add_argument("--dsn", required=True)
    shadow.add_argument("--baseline-profile", default="rules")
    shadow.add_argument("--candidate-profile", required=True)
    shadow.add_argument("--public-cases", type=Path, default=DEFAULT_PUBLIC_CASES)
    shadow.add_argument("--private-cases", type=Path)
    shadow.add_argument("--matrix", type=Path, default=DEFAULT_PROVIDER_MATRIX)
    shadow.add_argument("--minimum-cases-per-split", type=int, default=100)
    shadow.add_argument("--output", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "promote-feedback":
            report = promote_feedback(
                PostgresFeedbackSampleSource(args.dsn),
                args.tenant_id,
                args.output,
                limit=args.limit,
                replace=args.replace,
            )
            _print_json(report)
            return 0
        if args.command == "compare":
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
            report = compare_evaluations(
                baseline,
                candidate,
                maximum_metric_drop=args.maximum_metric_drop,
            )
            _write_optional(report, args.output)
            return 0 if report["verdict"] == "promote" else 1
        report = shadow_evaluate(
            dsn=args.dsn,
            baseline_profile=args.baseline_profile,
            candidate_profile=args.candidate_profile,
            public_cases=args.public_cases,
            private_cases=args.private_cases,
            matrix_path=args.matrix,
            minimum_cases_per_split=args.minimum_cases_per_split,
        )
        _write_optional(report, args.output)
        return 0 if report["regression"]["verdict"] == "promote" else 1
    except (OSError, TypeError, ValueError, psycopg.Error) as exc:
        print(f"Agent quality operation failed: {exc}", file=sys.stderr)
        return 2


def _write_optional(report: dict[str, Any], output: Path | None) -> None:
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_json(report)


def _print_json(report: dict[str, Any]) -> None:
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", end="")


if __name__ == "__main__":
    sys.exit(main())
