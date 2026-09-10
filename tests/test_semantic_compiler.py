from datetime import date
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from insightflow_query.catalog import SemanticCatalog
from insightflow_query.compiler import SemanticSqlCompiler
from insightflow_query.errors import QueryExecutionError, SemanticQueryError
from insightflow_query.executor import PostgresExecutor
from insightflow_query.models import (
    AnalysisRequest,
    CompareRequest,
    DrillDownRequest,
    SemanticFilter,
    TimeRange,
)


@pytest.fixture(scope="module")
def compiler():
    return SemanticSqlCompiler(SemanticCatalog.load())


def test_query_compiles_allowlisted_metrics_and_parameterized_filters(compiler):
    request = AnalysisRequest(
        metrics=["gmv", "gross_profit"],
        dimensions=["region"],
        time_range=TimeRange(start=date(2026, 8, 1), end=date(2026, 8, 31)),
        filters=[SemanticFilter(dimension="channel", value="Douyin' OR 1=1")],
        limit=10,
    )
    plan = compiler.compile_query(request)
    assert "SUM(gmv)" in plan.sql
    assert "channel = %s" in plan.sql
    assert "OR 1=1" not in plan.sql
    assert plan.parameters[-2:] == ("Douyin' OR 1=1", 10)
    assert ";" not in plan.sql


def test_compare_compiles_period_pivot(compiler):
    request = CompareRequest(
        metric="gross_profit",
        dimensions=["region"],
        current={"start": "2026-08-01", "end": "2026-08-31"},
        baseline={"start": "2026-07-01", "end": "2026-07-31"},
    )
    plan = compiler.compile_compare(request)
    assert plan.kind == "compare"
    assert "SET " not in plan.sql
    assert "absolute_change" in plan.sql
    assert 'ORDER BY "absolute_change" DESC' in plan.sql
    assert len(plan.parameters) == 9


def test_drill_down_respects_controlled_change_order(compiler):
    request = DrillDownRequest(
        metric="gross_profit",
        dimension="region",
        current={"start": "2026-08-01", "end": "2026-08-31"},
        baseline={"start": "2026-07-01", "end": "2026-07-31"},
        order_by=[{"field": "change", "direction": "asc"}],
    )

    plan = compiler.compile_drill_down(request)

    assert 'ORDER BY "change" ASC' in plan.sql


def test_unknown_metric_mixed_dataset_and_unsupported_dimension_fail(compiler):
    common = {"time_range": {"start": "2026-08-01", "end": "2026-08-31"}}
    with pytest.raises(SemanticQueryError, match="unknown metric"):
        compiler.compile_query(AnalysisRequest(metrics=["not_real"], **common))
    with pytest.raises(SemanticQueryError, match="same dataset"):
        compiler.compile_query(AnalysisRequest(metrics=["gmv", "cac"], **common))
    with pytest.raises(SemanticQueryError, match="not supported"):
        compiler.compile_query(AnalysisRequest(metrics=["cac"], dimensions=["category"], **common))


def test_request_limits_and_range_rules_are_enforced():
    with pytest.raises(ValidationError):
        AnalysisRequest(metrics=["gmv"], time_range={"start": "2025-01-01", "end": "2026-08-31"})
    with pytest.raises(ValidationError):
        CompareRequest(
            metric="gmv",
            current={"start": "2026-08-01", "end": "2026-08-31"},
            baseline={"start": "2026-08-15", "end": "2026-09-15"},
        )
    with pytest.raises(ValidationError):
        SemanticFilter(dimension="region;drop", value="华东")
    with pytest.raises(ValidationError):
        DrillDownRequest(
            metric="gmv",
            dimension="region",
            current={"start": "2026-08-01", "end": "2026-08-31"},
            baseline={"start": "2026-08-15", "end": "2026-09-15"},
        )


def test_executor_rejects_mutating_or_multi_statement_sql():
    with pytest.raises(QueryExecutionError):
        PostgresExecutor._assert_read_only_sql("SELECT 1; DROP TABLE orders")
    with pytest.raises(QueryExecutionError):
        PostgresExecutor._assert_read_only_sql(
            "WITH changed AS (DELETE FROM orders RETURNING *) SELECT * FROM changed"
        )


def test_all_golden_cases_compile(compiler):
    cases = yaml.safe_load(Path("evals/golden_cases.yaml").read_text(encoding="utf-8"))["cases"]
    assert len(cases) == 31
    for case in cases:
        if case["kind"] == "query":
            plan = compiler.compile_query(AnalysisRequest.model_validate(case["request"]))
        elif case["kind"] == "compare":
            plan = compiler.compile_compare(CompareRequest.model_validate(case["request"]))
        else:
            plan = compiler.compile_drill_down(DrillDownRequest.model_validate(case["request"]))
        assert plan.sql.startswith(("SELECT", "WITH")), case["id"]
        assert plan.parameters[-1] <= 1000, case["id"]
