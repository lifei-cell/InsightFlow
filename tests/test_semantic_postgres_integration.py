from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
import yaml

from insightflow_agent.evaluation import evaluate_agent
from insightflow_agent.feedback_promotion import PostgresFeedbackSampleSource, build_feedback_suite
from insightflow_agent.intent_resolver import build_intent_resolver
from insightflow_agent.job_models import AnalysisJobBudget
from insightflow_agent.job_service import AnalysisJobService
from insightflow_agent.job_store_postgres import PostgresAnalysisJobStore
from insightflow_agent.models import AgentRequest, FeedbackRequest
from insightflow_agent.parser import NaturalLanguageIntentParser
from insightflow_agent.planner import ControlledAnalysisPlanner
from insightflow_agent.security import AuthPrincipal, CursorCodec, StaticBearerAuthenticator
from insightflow_agent.service import ControlledAgentService
from insightflow_agent.store import (
    IdempotencyConflictError,
    RetentionPolicy,
    RunNotFoundError,
    SessionAccessDeniedError,
)
from insightflow_agent.store_postgres import PostgresAgentRunStore
from insightflow_agent.workspace_models import AnomalySubscriptionRequest, FavoriteRequest
from insightflow_agent.workspace_service import AnalysisWorkspaceService
from insightflow_agent.workspace_store_postgres import PostgresWorkspaceStore
from insightflow_data.schema_drift import inspect_schema_drift
from insightflow_query.api import create_app
from insightflow_query.catalog import SemanticCatalog
from insightflow_query.evaluation import evaluate
from insightflow_query.executor import PostgresExecutor
from insightflow_query.models import AnalysisRequest, CompareRequest, DrillDownRequest
from insightflow_query.service import SemanticQueryService

pytestmark = pytest.mark.skipif(
    not os.getenv("INSIGHTFLOW_TEST_DSN"), reason="INSIGHTFLOW_TEST_DSN is not configured"
)


@pytest.fixture(scope="module")
def query_service():
    return SemanticQueryService(SemanticCatalog.load(), PostgresExecutor(os.environ["INSIGHTFLOW_TEST_DSN"]))


def test_semantic_dataset_schema_matches_database_contract():
    raw = yaml.safe_load(Path("semantic/metrics.yaml").read_text(encoding="utf-8"))

    report = inspect_schema_drift(os.environ["INSIGHTFLOW_TEST_DSN"], raw["datasets"])

    assert report["status"] == "passed"
    assert {item["dataset"] for item in report["datasets"]} == {"sales", "marketing", "traffic"}

    raw["datasets"]["sales"]["schema"]["gmv"] = "text"
    drift = inspect_schema_drift(os.environ["INSIGHTFLOW_TEST_DSN"], raw["datasets"])
    sales = next(item for item in drift["datasets"] if item["dataset"] == "sales")
    assert drift["status"] == "drift"
    assert sales["type_mismatches"] == [
        {"column": "gmv", "expected": "text", "actual": "numeric"}
    ]


def test_query_matches_ci_ground_truth(query_service):
    truth = json.loads(Path("data/fixtures/ci/ground_truth/ground_truth.json").read_text(encoding="utf-8"))
    response = query_service.query(
        AnalysisRequest(
            metrics=["gmv", "gross_profit"], time_range={"start": "2026-08-01", "end": "2026-08-31"}
        )
    )
    assert response.data[0]["gmv"] == Decimal(truth["monthly_metrics"]["2026-08"]["gmv"])
    assert response.data[0]["gross_profit"] == Decimal(truth["monthly_metrics"]["2026-08"]["gross_profit"])


@pytest.mark.parametrize(
    ("dimension", "expected"), (("region", "华东"), ("category", "美妆"), ("channel", "Douyin"))
)
def test_compare_finds_expected_root_cause_path(query_service, dimension, expected):
    response = query_service.compare(
        CompareRequest(
            metric="gross_profit",
            dimensions=[dimension],
            current={"start": "2026-08-01", "end": "2026-08-31"},
            baseline={"start": "2026-07-01", "end": "2026-07-31"},
        )
    )
    assert response.data[0][dimension] == expected


def test_all_30_golden_cases_execute(query_service):
    cases = yaml.safe_load(Path("evals/golden_cases.yaml").read_text(encoding="utf-8"))["cases"]
    for case in cases:
        if case["kind"] == "query":
            response = query_service.query(AnalysisRequest.model_validate(case["request"]))
        elif case["kind"] == "compare":
            response = query_service.compare(CompareRequest.model_validate(case["request"]))
        else:
            response = query_service.drill_down(DrillDownRequest.model_validate(case["request"]))
        assert response.evidence.row_count > 0, case["id"]
        assert response.evidence.row_count <= case["request"]["limit"], case["id"]


def test_http_api_executes_against_postgres(query_service):
    async def send_request():
        token = "postgres-test-token-with-32-characters"
        principal = AuthPrincipal(
            tenant_id=UUID("10000000-0000-0000-0000-000000000002"),
            user_id=UUID("20000000-0000-0000-0000-000000000002"),
        )
        app = create_app(
            query_service.executor,
            authenticator=StaticBearerAuthenticator.from_plaintext({token: principal}),
            cursor_codec=CursorCodec(b"postgres-cursor-secret-with-32-bytes"),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/api/v1/analytics/drill-down",
                json={
                    "metric": "gross_profit",
                    "dimension": "region",
                    "current": {"start": "2026-08-01", "end": "2026-08-31"},
                    "baseline": {"start": "2026-07-01", "end": "2026-07-31"},
                },
                headers={"Authorization": f"Bearer {token}"},
            )

    response = asyncio.run(send_request())
    assert response.status_code == 200
    assert response.json()["data"][0]["region"] == "华东"


def test_async_analysis_job_persists_step_progress_in_postgres(query_service):
    async def run_job():
        token = "postgres-job-token-with-32-characters"
        principal = AuthPrincipal(
            tenant_id=UUID("10000000-0000-0000-0000-000000000012"),
            user_id=UUID("20000000-0000-0000-0000-000000000012"),
        )
        app = create_app(
            query_service.executor,
            authenticator=StaticBearerAuthenticator.from_plaintext({token: principal}),
            cursor_codec=CursorCodec(b"postgres-job-cursor-secret-32-bytes"),
            embedded_job_worker=True,
        )
        headers = {"Authorization": f"Bearer {token}"}
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                accepted = await client.post(
                    "/api/v1/agent/jobs",
                    headers=headers,
                    json={
                        "question": "2026年8月毛利为什么下降",
                        "budget": {"max_steps": 8, "timeout_seconds": 30},
                    },
                )
                assert accepted.status_code == 202
                job_id = accepted.json()["job_id"]
                body = accepted.json()
                for _ in range(100):
                    if body["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                    response = await client.get(
                        f"/api/v1/agent/jobs/{job_id}", headers=headers
                    )
                    assert response.status_code == 200
                    body = response.json()
                assert body["status"] == "completed"
                run = await client.get(
                    f"/api/v1/agent/runs/{body['analysis_id']}", headers=headers
                )
                assert run.status_code == 200
                return job_id, body, run.json()["response"]
        finally:
            app.state.job_manager.shutdown()

    job_id, body, result = asyncio.run(run_job())

    assert body["status"] == "completed"
    assert body["progress"]["total_steps"] == 6
    assert body["progress"]["finished_steps"] == 6
    assert all(step["status"] == "completed" for step in body["steps"])
    with psycopg.connect(os.environ["INSIGHTFLOW_TEST_DSN"]) as connection:
        stored = connection.execute(
            "SELECT status, jsonb_array_length(steps_json), analysis_id, recovery_count "
            "FROM agent.analysis_jobs WHERE job_id = %s",
            (UUID(job_id),),
        ).fetchone()
    assert stored is not None
    assert stored[0:2] == ("completed", 6)
    assert str(stored[2]) == body["analysis_id"]
    assert stored[3] == 0
    with psycopg.connect(os.environ["INSIGHTFLOW_TEST_DSN"]) as connection:
        result_job = connection.execute(
            "SELECT source_job_id FROM agent.analysis_runs WHERE analysis_id = %s",
            (UUID(body["analysis_id"]),),
        ).fetchone()
    assert result_job == (UUID(job_id),)
    assert result["status"] == "completed"
    path = [
        trace["response"]["data"][0][trace["resolved_request"]["dimension"]]
        for trace in result["traces"]
        if trace["operation"] == "drill_down"
    ]
    assert path == ["华东", "美妆", "Douyin"]
    evidence_steps = {e["evidence_id"]: e["step_id"] for e in result["evidence"]}
    traces = {trace["step_id"]: trace for trace in result["traces"]}
    rate_claims = [
        claim for claim in result["answer"]["claims"] if claim["source_field"] == "change_rate"
    ]
    assert rate_claims
    for claim in rate_claims:
        source_rows = traces[evidence_steps[claim["evidence_id"]]]["response"]["data"]
        source = next(
            row for row in source_rows
            if all(str(row[field]) == str(value) for field, value in claim["selector"].items())
        )
        assert Decimal(str(claim["value"])) == Decimal(str(source["change_rate"]))



def test_postgres_job_claim_is_exclusive_across_workers():
    dsn = os.environ["INSIGHTFLOW_TEST_DSN"]
    principal = AuthPrincipal(
        tenant_id=UUID("10000000-0000-0000-0000-000000000014"),
        user_id=UUID("20000000-0000-0000-0000-000000000014"),
    )
    store_a = PostgresAnalysisJobStore(dsn)
    store_b = PostgresAnalysisJobStore(dsn)
    accepted = AnalysisJobService(store_a, RetentionPolicy()).submit(
        AgentRequest(question="2026年8月GMV是多少"),
        AnalysisJobBudget(),
        principal,
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(
            executor.map(
                lambda item: item[0].claim_next(item[1], uuid4(), 60),
                [(store_a, "worker-a"), (store_b, "worker-b")],
            )
        )

    claimed = [claim for claim in claims if claim is not None]
    assert len(claimed) == 1
    assert claimed[0].job.job_id == accepted.job_id
    store_a.finish_job(
        accepted.job_id,
        principal,
        claimed[0].lease_token,
        "cancelled",
        error_code="test_cleanup",
    )


def test_postgres_api_can_queue_for_an_external_worker(query_service):
    async def enqueue():
        token = "postgres-external-worker-token-32"
        principal = AuthPrincipal(
            tenant_id=UUID("10000000-0000-0000-0000-000000000015"),
            user_id=UUID("20000000-0000-0000-0000-000000000015"),
        )
        app = create_app(
            query_service.executor,
            authenticator=StaticBearerAuthenticator.from_plaintext({token: principal}),
            cursor_codec=CursorCodec(b"external-worker-cursor-secret-32b"),
            embedded_job_worker=False,
        )
        headers = {"Authorization": f"Bearer {token}"}
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                accepted = await client.post(
                    "/api/v1/agent/jobs",
                    headers=headers,
                    json={"question": "2026年8月GMV是多少"},
                )
                body = accepted.json()
                assert accepted.status_code == 202
                assert body["status"] == "queued"
                fetched = await client.get(
                    f"/api/v1/agent/jobs/{body['job_id']}", headers=headers
                )
                assert fetched.json()["status"] == "queued"
                await client.post(
                    f"/api/v1/agent/jobs/{body['job_id']}/cancel", headers=headers
                )
        finally:
            app.state.job_manager.shutdown()

    asyncio.run(enqueue())


def test_postgres_async_job_cancel_and_retry(query_service):
    class BlockingExecutor(PostgresExecutor):
        def __init__(self, dsn):
            super().__init__(dsn)
            self.started = Event()
            self.release = Event()
            self.block = True

        def execute(self, plan):
            self.started.set()
            if self.block:
                self.release.wait(timeout=3)
            return super().execute(plan)

    async def run_flow():
        token = "postgres-cancel-token-with-32-characters"
        principal = AuthPrincipal(
            tenant_id=UUID("10000000-0000-0000-0000-000000000013"),
            user_id=UUID("20000000-0000-0000-0000-000000000013"),
        )
        executor = BlockingExecutor(os.environ["INSIGHTFLOW_TEST_DSN"])
        app = create_app(
            executor,
            authenticator=StaticBearerAuthenticator.from_plaintext({token: principal}),
            cursor_codec=CursorCodec(b"postgres-cancel-cursor-secret-32b"),
            embedded_job_worker=True,
        )
        headers = {"Authorization": f"Bearer {token}"}
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                accepted = await client.post(
                    "/api/v1/agent/jobs",
                    headers=headers,
                    json={"question": "2026年8月GMV是多少"},
                )
                job_id = accepted.json()["job_id"]
                assert await asyncio.to_thread(executor.started.wait, 2)
                cancelling = await client.post(
                    f"/api/v1/agent/jobs/{job_id}/cancel", headers=headers
                )
                assert cancelling.status_code == 202
                executor.release.set()
                cancelled = cancelling.json()
                for _ in range(100):
                    if cancelled["status"] == "cancelled":
                        break
                    await asyncio.sleep(0.02)
                    cancelled = (
                        await client.get(f"/api/v1/agent/jobs/{job_id}", headers=headers)
                    ).json()

                executor.block = False
                retried = await client.post(
                    f"/api/v1/agent/jobs/{job_id}/retry", headers=headers
                )
                retry_body = retried.json()
                for _ in range(100):
                    if retry_body["status"] == "completed":
                        break
                    await asyncio.sleep(0.02)
                    retry_body = (
                        await client.get(
                            f"/api/v1/agent/jobs/{retry_body['job_id']}", headers=headers
                        )
                    ).json()
                return cancelled, retry_body
        finally:
            executor.release.set()
            app.state.job_manager.shutdown()

    cancelled, retried = asyncio.run(run_flow())

    assert cancelled["status"] == "cancelled"
    assert cancelled["error_code"] == "analysis_cancelled"
    assert retried["status"] == "completed"
    assert retried["retry_of_job_id"] == cancelled["job_id"]
    assert retried["attempt"] == 2


def test_readonly_role_is_provisioned():
    with psycopg.connect(os.environ["INSIGHTFLOW_TEST_DSN"]) as connection:
        role = connection.execute(
            "SELECT rolcanlogin, rolsuper FROM pg_roles WHERE rolname = 'insightflow_reader'"
        ).fetchone()
    assert role == (False, False)


def test_golden_evaluation_runner_passes():
    report = evaluate(os.environ["INSIGHTFLOW_TEST_DSN"])
    assert report["cases"] == report["passed"] == 31
    assert report["failed"] == 0


def test_controlled_agent_root_cause_matches_private_ground_truth(query_service):
    catalog = SemanticCatalog.load()
    truth = json.loads(
        Path("data/fixtures/ci/ground_truth/ground_truth.json").read_text(encoding="utf-8")
    )
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog), ControlledAnalysisPlanner(catalog), query_service
    )

    response = agent.analyze(AgentRequest(question="2026年8月毛利为什么下降"))

    assert response.status == "completed"
    path = [
        trace.response.data[0][trace.resolved_request["dimension"]]
        for trace in response.traces
        if trace.operation == "drill_down"
    ]
    assert path == ["华东", "美妆", "Douyin"]
    expected_path = " → ".join(truth["root_cause"]["path"])
    assert expected_path in response.answer.summary
    assert all(trace.response.evidence.sql.startswith(("SELECT", "WITH")) for trace in response.traces)
    assert all(claim.evidence_id for claim in response.answer.claims)


def test_agent_public_evaluation_quality_gates(artifact_dir):
    private_cases = artifact_dir / "private-agent.yaml"
    private_cases.write_text(
        """version: 1
visibility: private
cases:
  - id: HIDDEN-01
    question: 2026年8月GMV是多少
    expected: {status: completed, intent: {kind: query, metric_ids: [gmv]}}
""",
        encoding="utf-8",
    )
    report = evaluate_agent(
        os.environ["INSIGHTFLOW_TEST_DSN"],
        private_cases=private_cases,
        minimum_cases_per_split=1,
        require_all_segments=False,
    )

    assert report["passed"] is True
    assert report["metrics"]["intent_accuracy"] >= 0.90
    assert report["metrics"]["numeric_fact_consistency"] == 1.0
    assert report["metrics"]["intent_total"] == 111
    assert report["metrics"]["fact_total"] == 19
    assert "results" not in report["splits"]["private"]

    fallback_public = artifact_dir / "fallback-public.yaml"
    fallback_public.write_text(
        """version: 1
visibility: public
cases:
  - id: RELEASE-01
    question: 2026年8月GMV是多少
    expected: {status: completed, intent: {kind: query, metric_ids: [gmv]}}
    expected_facts:
      - {metric_id: gmv, source_field: gmv, value: '698375.04'}
""",
        encoding="utf-8",
    )
    catalog = SemanticCatalog.load()
    fallback_report = evaluate_agent(
        os.environ["INSIGHTFLOW_TEST_DSN"],
        public_cases=fallback_public,
        intent_resolver=build_intent_resolver(
            catalog, provider_name="openai", api_key=""
        ),
        minimum_cases_per_split=1,
        require_all_segments=False,
    )
    assert fallback_report["gates"]["intent_accuracy"] is True
    assert fallback_report["gates"]["numeric_fact_consistency"] is True
    assert fallback_report["gates"]["llm_provider_coverage"] is False
    assert fallback_report["passed"] is False


def test_postgres_agent_run_context_and_feedback_roundtrip(query_service):
    catalog = SemanticCatalog.load()
    store = PostgresAgentRunStore(os.environ["INSIGHTFLOW_TEST_DSN"])
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog),
        ControlledAnalysisPlanner(catalog),
        query_service,
        store,
    )
    first = agent.analyze(AgentRequest(question="2026年8月GMV是多少"))
    followup = agent.analyze(
        AgentRequest(question="那7月呢", session_id=first.session_id)
    )

    stored = store.get_run(followup.analysis_id)
    assert stored is not None
    assert stored.turn_index == 2
    assert stored.response.context.source_analysis_ids == [first.analysis_id]
    with psycopg.connect(os.environ["INSIGHTFLOW_TEST_DSN"]) as connection:
        tracked_versions = connection.execute(
            """
            SELECT prompt_id, model_id, catalog_hash
            FROM agent.analysis_runs WHERE analysis_id = %s
            """,
            (followup.analysis_id,),
        ).fetchone()
    assert tracked_versions == (
        "typed-intent-adapter",
        "deterministic-rules-engine",
        catalog.hash,
    )
    feedback = store.add_feedback(
        followup.analysis_id,
        FeedbackRequest(rating=1, comment="数据库回放正确"),
        f"feedback:postgres:{followup.analysis_id}",
    )
    assert feedback.analysis_id == followup.analysis_id


def test_postgres_agent_store_enforces_ownership_idempotency_masking_and_retention(query_service):
    catalog = SemanticCatalog.load()
    store = PostgresAgentRunStore(os.environ["INSIGHTFLOW_TEST_DSN"])
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog),
        ControlledAnalysisPlanner(catalog),
        query_service,
        store,
    )
    owner = AuthPrincipal(
        tenant_id=UUID("30000000-0000-0000-0000-000000000001"),
        user_id=UUID("40000000-0000-0000-0000-000000000001"),
    )
    foreign = AuthPrincipal(
        tenant_id=UUID("30000000-0000-0000-0000-000000000002"),
        user_id=UUID("40000000-0000-0000-0000-000000000002"),
    )
    email = "private@example.com"
    response = agent.analyze(
        AgentRequest(question=f"2026年8月GMV是多少，联系人 {email}"),
        owner,
    )

    owned = store.get_run(response.analysis_id, owner)
    assert owned is not None
    assert owned.tenant_id == owner.tenant_id
    assert email not in owned.question
    assert store.get_run(response.analysis_id, foreign) is None
    with pytest.raises(SessionAccessDeniedError):
        store.assert_session_access(response.session_id, foreign)
    with pytest.raises(SessionAccessDeniedError):
        store.list_runs(response.session_id, principal=foreign)
    with pytest.raises(RunNotFoundError):
        store.add_feedback(
            response.analysis_id,
            FeedbackRequest(rating=1),
            "feedback:foreign:db",
            foreign,
        )

    feedback_request = FeedbackRequest(
        rating=1,
        comment=f"联系 {email}",
        correction={"token": "sk-private-value-123456"},
    )
    first = store.add_feedback(
        response.analysis_id,
        feedback_request,
        "feedback:idempotent:db",
        owner,
    )
    replay = store.add_feedback(
        response.analysis_id,
        feedback_request,
        "feedback:idempotent:db",
        owner,
    )
    assert replay.feedback_id == first.feedback_id
    assert email not in (first.comment or "")
    assert first.correction == {"token": "[REDACTED]"}
    with pytest.raises(IdempotencyConflictError):
        store.add_feedback(
            response.analysis_id,
            FeedbackRequest(rating=-1),
            "feedback:idempotent:db",
            owner,
        )

    with psycopg.connect(os.environ["INSIGHTFLOW_TEST_DSN"]) as connection:
        connection.execute(
            "UPDATE agent.feedback SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
            "WHERE analysis_id = %s",
            (response.analysis_id,),
        )
        connection.execute(
            "UPDATE agent.analysis_runs SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
            "WHERE analysis_id = %s",
            (response.analysis_id,),
        )
        connection.execute(
            "UPDATE agent.sessions SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
            "WHERE session_id = %s",
            (response.session_id,),
        )
    purged = store.purge_expired()
    assert purged.sessions >= 1
    assert purged.runs >= 1
    assert purged.feedback >= 1
    assert store.get_run(response.analysis_id, owner) is None


def test_negative_feedback_can_be_promoted_to_tenant_scoped_private_sample(query_service):
    catalog = SemanticCatalog.load()
    store = PostgresAgentRunStore(os.environ["INSIGHTFLOW_TEST_DSN"])
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog),
        ControlledAnalysisPlanner(catalog),
        query_service,
        store,
    )
    owner = AuthPrincipal(
        tenant_id=UUID("30000000-0000-0000-0000-000000000011"),
        user_id=UUID("40000000-0000-0000-0000-000000000011"),
    )
    response = agent.analyze(AgentRequest(question="查询2026年8月GMV"), owner)
    store.add_feedback(
        response.analysis_id,
        FeedbackRequest(
            rating=-1,
            correction={
                "evaluation_case": {
                    "expected": {
                        "status": "completed",
                        "intent": {"kind": "query", "metric_ids": ["gmv"]},
                    },
                    "tags": ["production_failure"],
                }
            },
        ),
        f"feedback:promotion:{response.analysis_id}",
        owner,
    )

    rows = PostgresFeedbackSampleSource(os.environ["INSIGHTFLOW_TEST_DSN"]).candidates(
        owner.tenant_id, 10
    )
    suite = build_feedback_suite(rows)

    assert suite["visibility"] == "private"
    assert suite["source"]["selected"] >= 1
    assert suite["cases"][0]["question"] == "查询2026年8月GMV"


def test_postgres_workspace_persists_favorites_shares_and_anomaly_events(query_service):
    catalog = SemanticCatalog.load()
    run_store = PostgresAgentRunStore(os.environ["INSIGHTFLOW_TEST_DSN"])
    workspace_store = PostgresWorkspaceStore(os.environ["INSIGHTFLOW_TEST_DSN"])
    service = AnalysisWorkspaceService(catalog, run_store, workspace_store, query_service)
    agent = ControlledAgentService(
        NaturalLanguageIntentParser(catalog),
        ControlledAnalysisPlanner(catalog),
        query_service,
        run_store,
    )
    owner = AuthPrincipal(
        tenant_id=UUID("30000000-0000-0000-0000-000000000021"),
        user_id=UUID("40000000-0000-0000-0000-000000000021"),
    )
    response = agent.analyze(AgentRequest(question="查询2026年8月GMV"), owner)
    run = run_store.get_run(response.analysis_id, owner)
    assert run is not None

    service.favorite(run, FavoriteRequest(note="数据库收藏"), owner)
    share = service.create_share(run, 7, owner)
    subscription = service.create_subscription(
        AnomalySubscriptionRequest(
            name="GMV 波动",
            metric_id="gmv",
            direction="absolute",
            threshold_percent=0,
        ),
        owner,
    )
    checked = service.check_subscription(subscription, owner, date(2026, 8, 31))

    assert service.favorites(owner)[0].run.analysis_id == response.analysis_id
    assert service.resolve_share(share.token) is not None
    assert checked.triggered is True
    assert workspace_store.list_anomaly_events(owner)[0].event_id == checked.event_id
