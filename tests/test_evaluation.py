from __future__ import annotations

import json
from types import SimpleNamespace

import yaml

import insightflow_query.evaluation as evaluation


class FakeService:
    def __init__(self, catalog, executor):
        self.catalog = catalog

    @staticmethod
    def _response(request):
        row = {name: "expected" for name in getattr(request, "dimensions", [])}
        if hasattr(request, "dimension"):
            row[request.dimension] = "expected"
        return SimpleNamespace(
            data=[row],
            evidence=SimpleNamespace(row_count=1, elapsed_ms=2.5, evidence_hash="a" * 64),
        )

    query = _response
    compare = _response
    drill_down = _response


def write_cases(path):
    path.write_text(
        yaml.safe_dump(
            {
                "cases": [
                    {
                        "id": "query",
                        "kind": "query",
                        "request": {
                            "metrics": ["gmv"],
                            "time_range": {"start": "2026-08-01", "end": "2026-08-31"},
                        },
                    },
                    {
                        "id": "compare",
                        "kind": "compare",
                        "request": {
                            "metric": "gmv",
                            "dimensions": ["region"],
                            "current": {"start": "2026-08-01", "end": "2026-08-31"},
                            "baseline": {"start": "2026-07-01", "end": "2026-07-31"},
                        },
                        "expected_first": {"region": "expected"},
                    },
                    {
                        "id": "drill",
                        "kind": "drill_down",
                        "request": {
                            "metric": "gmv",
                            "dimension": "region",
                            "current": {"start": "2026-08-01", "end": "2026-08-31"},
                        },
                        "expected_first": {"region": "wrong"},
                    },
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )


def test_evaluate_reports_passes_failures_and_latency(monkeypatch, artifact_dir):
    cases = artifact_dir / "cases.yaml"
    write_cases(cases)
    monkeypatch.setattr(evaluation, "PostgresExecutor", lambda dsn, timeout: object())
    monkeypatch.setattr(evaluation, "SemanticQueryService", FakeService)

    report = evaluation.evaluate("postgresql://test", cases)

    assert report["cases"] == 3
    assert report["suite_version"] == 1
    assert report["passed"] == 2
    assert report["failed"] == 1
    assert report["latency_ms"] == {"mean": 2.5, "max": 2.5}
    assert "expected wrong" in report["results"][2]["errors"][0]


def test_evaluation_main_writes_report_and_returns_failure(monkeypatch, artifact_dir, capsys):
    output = artifact_dir / "report.json"
    monkeypatch.setattr(
        evaluation,
        "evaluate",
        lambda *args, **kwargs: {"cases": 1, "passed": 0, "failed": 1},
    )

    assert evaluation.main(["--dsn", "postgresql://test", "--output", str(output)]) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["failed"] == 1
    assert '"failed": 1' in capsys.readouterr().out
