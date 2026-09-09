from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import UUID

import httpx

from insightflow_agent.security import AuthPrincipal, CursorCodec, StaticBearerAuthenticator
from insightflow_query.api import create_app
from insightflow_query.executor import ExecutionResult

TOKEN_A = "workspace-owner-token-with-32-characters"
TOKEN_B = "workspace-foreign-token-with-32-characters"
OWNER = AuthPrincipal(
    tenant_id=UUID("51000000-0000-0000-0000-000000000001"),
    user_id=UUID("52000000-0000-0000-0000-000000000001"),
)
FOREIGN = AuthPrincipal(
    tenant_id=UUID("51000000-0000-0000-0000-000000000002"),
    user_id=UUID("52000000-0000-0000-0000-000000000002"),
)


class WorkspaceExecutor:
    def execute(self, plan):
        if plan.kind == "query":
            return ExecutionResult([{"gmv": Decimal("100.00")}], 1.0)
        return ExecutionResult(
            [
                {
                    "baseline_value": Decimal("90.00"),
                    "current_value": Decimal("100.00"),
                    "change": Decimal("10.00"),
                    "absolute_change": Decimal("10.00"),
                    "change_rate": Decimal("0.111111"),
                }
            ],
            1.0,
        )

    def health(self):
        return True


def workspace_app():
    return create_app(
        WorkspaceExecutor(),
        authenticator=StaticBearerAuthenticator.from_plaintext(
            {TOKEN_A: OWNER, TOKEN_B: FOREIGN}
        ),
        cursor_codec=CursorCodec(b"workspace-cursor-secret-with-32-bytes"),
    )


def send(app, method, path, token=TOKEN_A, **kwargs):
    async def request():
        transport = httpx.ASGITransport(app=app)
        headers = dict(kwargs.pop("headers", {}))
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, headers=headers, **kwargs)

    return asyncio.run(request())


def analyze(app, question="查询2026年8月GMV", token=TOKEN_A):
    return send(app, "POST", "/api/v1/agent/analyze", token, json={"question": question})


def test_workbench_and_shared_view_are_served_without_embedding_credentials():
    app = workspace_app()
    try:
        page = send(app, "GET", "/workbench", token=None)
        script = send(app, "GET", "/workbench-assets/workbench.js", token=None)
        shared = send(app, "GET", "/shared", token=None)

        assert page.status_code == script.status_code == shared.status_code == 200
        assert "分析工作台" in page.text
        assert "sessionStorage" in script.text
        assert TOKEN_A not in page.text + script.text
    finally:
        app.state.job_manager.shutdown()


def test_global_history_is_owner_scoped_and_uses_signed_cursor():
    app = workspace_app()
    try:
        for month in ("8", "7", "6"):
            assert analyze(app, f"查询2026年{month}月GMV").status_code == 200
        page = send(app, "GET", "/api/v1/agent/runs?limit=2").json()

        assert len(page["items"]) == 2
        assert page["next_cursor"]
        second = send(
            app,
            "GET",
            f"/api/v1/agent/runs?limit=2&cursor={page['next_cursor']}",
        ).json()
        assert len(second["items"]) == 1
        assert (
            send(
                app,
                "GET",
                f"/api/v1/agent/runs?cursor={page['next_cursor']}",
                TOKEN_B,
            ).status_code
            == 400
        )
    finally:
        app.state.job_manager.shutdown()


def test_favorite_export_and_metric_explanation_complete_validation_flow():
    app = workspace_app()
    try:
        run = analyze(app).json()
        analysis_id = run["analysis_id"]
        saved = send(
            app,
            "PUT",
            f"/api/v1/agent/runs/{analysis_id}/favorite",
            json={"note": "月度复盘"},
        )

        assert saved.status_code == 200
        assert send(app, "GET", "/api/v1/agent/favorites").json()["items"][0]["run"][
            "analysis_id"
        ] == analysis_id
        assert (
            send(app, "GET", f"/api/v1/agent/runs/{analysis_id}/export?format=json").status_code
            == 200
        )
        csv_export = send(
            app, "GET", f"/api/v1/agent/runs/{analysis_id}/export?format=csv"
        )
        markdown = send(
            app, "GET", f"/api/v1/agent/runs/{analysis_id}/export?format=markdown"
        )
        assert "metric_id" in csv_export.text
        assert "验证信息" in markdown.text
        assert (
            send(app, "GET", f"/api/v1/agent/runs/{analysis_id}/export", TOKEN_B).status_code
            == 404
        )
        explanation = send(
            app, "GET", "/api/v1/semantic/metrics/gmv/explanation"
        ).json()
        assert explanation["metric"]["id"] == "gmv"
        assert len(explanation["catalog_hash"]) == 64
    finally:
        app.state.job_manager.shutdown()


def test_share_is_minimal_public_expiring_and_revocable():
    app = workspace_app()
    try:
        run = analyze(app).json()
        created = send(
            app,
            "POST",
            f"/api/v1/agent/runs/{run['analysis_id']}/shares",
            json={"expires_days": 3},
        ).json()
        resolved = send(
            app,
            "POST",
            "/api/v1/shared/analyses/resolve",
            token=None,
            json={"token": created["token"]},
        )

        assert resolved.status_code == 200
        assert resolved.json()["analysis_id"] == run["analysis_id"]
        assert "tenant_id" not in resolved.json()
        assert "traces" not in resolved.json()
        assert (
            send(app, "DELETE", f"/api/v1/agent/shares/{created['share_id']}", TOKEN_B).status_code
            == 404
        )
        assert (
            send(app, "DELETE", f"/api/v1/agent/shares/{created['share_id']}").status_code
            == 204
        )
        assert (
            send(
                app,
                "POST",
                "/api/v1/shared/analyses/resolve",
                token=None,
                json={"token": created["token"]},
            ).status_code
            == 404
        )
    finally:
        app.state.job_manager.shutdown()


def test_anomaly_subscription_checks_metric_and_records_triggered_event():
    app = workspace_app()
    try:
        subscription = send(
            app,
            "POST",
            "/api/v1/anomaly-subscriptions",
            json={
                "name": "GMV 波动",
                "metric_id": "gmv",
                "direction": "increase",
                "threshold_percent": 10,
                "interval_hours": 24,
            },
        ).json()
        checked = send(
            app,
            "POST",
            f"/api/v1/anomaly-subscriptions/{subscription['subscription_id']}/check"
            "?as_of=2026-08-31",
        ).json()

        assert checked["triggered"] is True
        assert checked["change_percent"] == 11.111111
        assert len(send(app, "GET", "/api/v1/anomaly-events").json()["items"]) == 1
        assert (
            send(
                app,
                "POST",
                f"/api/v1/anomaly-subscriptions/{subscription['subscription_id']}/check"
                "?as_of=2026-08-31",
                TOKEN_B,
            ).status_code
            == 404
        )
    finally:
        app.state.job_manager.shutdown()
