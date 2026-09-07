import asyncio
from decimal import Decimal

import httpx

from insightflow_query.api import create_app
from insightflow_query.errors import QueryExecutionError
from insightflow_query.executor import ExecutionResult


class FakeExecutor:
    def execute(self, plan):
        if plan.kind == "query":
            return ExecutionResult([{"region": "华东", "gross_profit": Decimal("123.45")}], 1.25)
        return ExecutionResult(
            [
                {
                    "region": "华东",
                    "baseline_value": Decimal("200"),
                    "current_value": Decimal("100"),
                    "change": Decimal("-100"),
                    "absolute_change": Decimal("100"),
                    "change_rate": Decimal("-0.5"),
                }
            ],
            1.5,
        )

    def health(self):
        return True


def request(app, method, path, **kwargs):
    async def send():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(send())


def test_metrics_and_health_endpoints():
    app = create_app(FakeExecutor())
    health = request(app, "GET", "/health")
    assert health.status_code == 200
    assert health.json()["database"] == "ok"
    metrics = request(app, "GET", "/api/v1/semantic/metrics")
    assert metrics.status_code == 200
    assert len(metrics.json()["metrics"]) == 13


def test_query_returns_data_context_and_evidence():
    app = create_app(FakeExecutor())
    response = request(
        app,
        "POST",
        "/api/v1/analytics/query",
        json={
            "metrics": ["gross_profit"],
            "dimensions": ["region"],
            "time_range": {"start": "2026-08-01", "end": "2026-08-31"},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["data"][0] == {"region": "华东", "gross_profit": "123.45"}
    assert body["metric_context"][0]["id"] == "gross_profit"
    assert body["evidence"]["row_count"] == 1
    assert len(body["evidence"]["evidence_hash"]) == 64
    assert body["evidence"]["sql"].startswith("SELECT")


def test_compare_and_drill_down_endpoints():
    app = create_app(FakeExecutor())
    common = {
        "metric": "gross_profit",
        "current": {"start": "2026-08-01", "end": "2026-08-31"},
        "baseline": {"start": "2026-07-01", "end": "2026-07-31"},
    }
    compare = request(app, "POST", "/api/v1/analytics/compare", json={**common, "dimensions": ["region"]})
    drill = request(app, "POST", "/api/v1/analytics/drill-down", json={**common, "dimension": "region"})
    assert compare.status_code == drill.status_code == 200
    assert compare.json()["kind"] == "compare"
    assert drill.json()["kind"] == "drill_down"


def test_semantic_errors_and_unconfigured_database_are_explicit(monkeypatch):
    app = create_app(FakeExecutor())
    invalid = request(
        app,
        "POST",
        "/api/v1/analytics/query",
        json={"metrics": ["missing"], "time_range": {"start": "2026-08-01", "end": "2026-08-31"}},
    )
    assert invalid.status_code == 400

    monkeypatch.delenv("INSIGHTFLOW_DATABASE_DSN", raising=False)
    unconfigured = create_app()
    response = request(
        unconfigured,
        "POST",
        "/api/v1/analytics/query",
        json={"metrics": ["gmv"], "time_range": {"start": "2026-08-01", "end": "2026-08-31"}},
    )
    assert response.status_code == 503
    assert request(unconfigured, "GET", "/health").json()["database"] == "unconfigured"


def test_database_errors_return_bad_gateway():
    class FailingExecutor(FakeExecutor):
        def execute(self, plan):
            raise QueryExecutionError("database timeout")

        def health(self):
            return False

    app = create_app(FailingExecutor())
    response = request(
        app,
        "POST",
        "/api/v1/analytics/query",
        json={"metrics": ["gmv"], "time_range": {"start": "2026-08-01", "end": "2026-08-31"}},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "database timeout"
    assert request(app, "GET", "/health").json()["status"] == "not_ready"


def test_agent_endpoint_returns_grounded_answer_and_clarification():
    app = create_app(FakeExecutor())
    completed = request(
        app,
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "2026年8月毛利是多少"},
    )
    clarification = request(
        app,
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "分析2026年8月数据"},
    )

    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    assert completed.json()["answer"]["claims"][0]["evidence_id"] == "evidence_1"
    assert completed.json()["intent_resolution"] == {
        "requested_provider_id": "rules",
        "selected_provider_id": "rules",
        "model_id": "deterministic-rules-engine",
        "model_version": "1.1.0",
        "attempts": 0,
        "duration_ms": completed.json()["intent_resolution"]["duration_ms"],
        "fallback": False,
        "fallback_reason": None,
    }
    assert clarification.status_code == 200
    assert clarification.json()["status"] == "needs_clarification"
    assert clarification.json()["traces"] == []


def test_agent_run_context_and_feedback_endpoints():
    app = create_app(FakeExecutor())
    first = request(
        app,
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "2026年8月GMV是多少"},
    ).json()
    followup = request(
        app,
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "那7月呢", "session_id": first["session_id"]},
    ).json()

    assert followup["context"]["inherited"] is True
    runs = request(
        app, "GET", f"/api/v1/agent/sessions/{first['session_id']}/runs"
    )
    assert runs.status_code == 200
    assert [run["turn_index"] for run in runs.json()] == [1, 2]
    stored = request(app, "GET", f"/api/v1/agent/runs/{followup['analysis_id']}")
    assert stored.json()["response"]["versions"]["model_id"] == "deterministic-rules-engine"
    feedback = request(
        app,
        "POST",
        f"/api/v1/agent/runs/{followup['analysis_id']}/feedback",
        json={"rating": 1, "comment": "准确"},
    )
    assert feedback.status_code == 200
    assert feedback.json()["analysis_id"] == followup["analysis_id"]
    assert request(app, "GET", "/api/v1/agent/runs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_agent_endpoint_translates_query_execution_errors():
    class FailingExecutor(FakeExecutor):
        def execute(self, plan):
            raise QueryExecutionError("agent database timeout")

    response = request(
        create_app(FailingExecutor()),
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "2026年8月毛利是多少"},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "agent database timeout"
