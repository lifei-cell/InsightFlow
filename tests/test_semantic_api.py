import asyncio
import time
from decimal import Decimal
from uuid import UUID

import httpx

from insightflow_agent.security import AuthPrincipal, CursorCodec, StaticBearerAuthenticator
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


TEST_TOKEN = "test-token-with-at-least-32-characters"
TEST_PRINCIPAL = AuthPrincipal(
    tenant_id=UUID("10000000-0000-0000-0000-000000000001"),
    user_id=UUID("20000000-0000-0000-0000-000000000001"),
)
TEST_AUTHENTICATOR = StaticBearerAuthenticator.from_plaintext({TEST_TOKEN: TEST_PRINCIPAL})
TEST_CURSOR_CODEC = CursorCodec(b"test-cursor-secret-with-32-bytes!!")


def secure_app(executor=None):
    return create_app(
        executor,
        authenticator=TEST_AUTHENTICATOR,
        cursor_codec=TEST_CURSOR_CODEC,
    )


def request(app, method, path, authenticated=True, **kwargs):
    async def send():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = dict(kwargs.pop("headers", {}))
            if authenticated:
                headers["Authorization"] = f"Bearer {TEST_TOKEN}"
            kwargs["headers"] = headers
            return await client.request(method, path, **kwargs)

    return asyncio.run(send())


def test_metrics_and_health_endpoints():
    app = secure_app(FakeExecutor())
    health = request(app, "GET", "/health")
    assert health.status_code == 200
    assert health.json()["database"] == "ok"
    assert health.json()["provider"]["status"] == "unconfigured"
    metrics = request(app, "GET", "/api/v1/semantic/metrics")
    assert metrics.status_code == 200
    assert len(metrics.json()["metrics"]) == 13
    worker_metrics = request(app, "GET", "/metrics", authenticated=False)
    assert worker_metrics.status_code == 200
    assert worker_metrics.headers["content-type"].startswith("text/plain")
    assert "insightflow_worker_queue_jobs 0" in worker_metrics.text


def test_query_returns_data_context_and_evidence():
    app = secure_app(FakeExecutor())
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
    app = secure_app(FakeExecutor())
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
    app = secure_app(FakeExecutor())
    invalid = request(
        app,
        "POST",
        "/api/v1/analytics/query",
        json={"metrics": ["missing"], "time_range": {"start": "2026-08-01", "end": "2026-08-31"}},
    )
    assert invalid.status_code == 400

    monkeypatch.delenv("INSIGHTFLOW_DATABASE_DSN", raising=False)
    unconfigured = secure_app()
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

    app = secure_app(FailingExecutor())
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
    app = secure_app(FakeExecutor())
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
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "fallback": False,
        "fallback_reason": None,
        "provider_request_id": None,
        "client_request_id": None,
        "rate_limits": {},
    }
    assert clarification.status_code == 200
    assert clarification.json()["status"] == "needs_clarification"
    assert clarification.json()["traces"] == []


def test_async_agent_job_api_submits_tracks_and_protects_retry_state():
    app = secure_app(FakeExecutor())
    try:
        accepted = request(
            app,
            "POST",
            "/api/v1/agent/jobs",
            json={
                "question": "2026年8月毛利为什么下降",
                "budget": {"max_steps": 8, "timeout_seconds": 30},
            },
        )
        assert accepted.status_code == 202
        job_id = accepted.json()["job_id"]

        deadline = time.monotonic() + 3
        body = accepted.json()
        while time.monotonic() < deadline and body["status"] != "completed":
            progress = request(app, "GET", f"/api/v1/agent/jobs/{job_id}")
            assert progress.status_code == 200
            body = progress.json()
            time.sleep(0.01)

        assert body["status"] == "completed"
        assert body["progress"] == {
            "total_steps": 6,
            "finished_steps": 6,
            "active_step_id": None,
            "percent": 100.0,
        }
        assert body["analysis_id"]
        worker_metrics = request(app, "GET", "/metrics", authenticated=False).text
        assert 'insightflow_worker_jobs_total{outcome="completed"} 1' in worker_metrics
        assert (
            'insightflow_worker_database_query_duration_seconds_count{outcome="success"} 3'
            in worker_metrics
        )
        retry = request(app, "POST", f"/api/v1/agent/jobs/{job_id}/retry")
        assert retry.status_code == 409
    finally:
        app.state.job_manager.shutdown()


def test_agent_run_context_and_feedback_endpoints():
    app = secure_app(FakeExecutor())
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
    runs = request(app, "GET", f"/api/v1/agent/sessions/{first['session_id']}/runs")
    assert runs.status_code == 200
    assert [run["turn_index"] for run in runs.json()["items"]] == [2, 1]
    assert runs.json()["next_cursor"] is None
    stored = request(app, "GET", f"/api/v1/agent/runs/{followup['analysis_id']}")
    assert stored.json()["response"]["versions"]["model_id"] == "deterministic-rules-engine"
    feedback = request(
        app,
        "POST",
        f"/api/v1/agent/runs/{followup['analysis_id']}/feedback",
        json={"rating": 1, "comment": "准确"},
        headers={"Idempotency-Key": "feedback:api:001"},
    )
    assert feedback.status_code == 200
    assert feedback.json()["analysis_id"] == followup["analysis_id"]
    assert request(app, "GET", "/api/v1/agent/runs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_agent_endpoint_translates_query_execution_errors():
    class FailingExecutor(FakeExecutor):
        def execute(self, plan):
            raise QueryExecutionError("agent database timeout")

    response = request(
        secure_app(FailingExecutor()),
        "POST",
        "/api/v1/agent/analyze",
        json={"question": "2026年8月毛利是多少"},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "agent database timeout"
