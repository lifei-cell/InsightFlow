from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
import pytest

import insightflow_query.api as api_module
from insightflow_agent.security import (
    AuthenticationConfigurationError,
    AuthPrincipal,
    CursorCodec,
    StaticBearerAuthenticator,
)
from insightflow_query.api import create_app
from insightflow_query.executor import ExecutionResult

TOKEN_A = "tenant-a-user-a-token-with-32-characters"
TOKEN_B = "tenant-b-user-b-token-with-32-characters"
TOKEN_C = "tenant-a-user-c-token-with-32-characters"
PRINCIPAL_A = AuthPrincipal(
    tenant_id=UUID("10000000-0000-0000-0000-000000000001"),
    user_id=UUID("20000000-0000-0000-0000-000000000001"),
)
PRINCIPAL_B = AuthPrincipal(
    tenant_id=UUID("10000000-0000-0000-0000-000000000002"),
    user_id=UUID("20000000-0000-0000-0000-000000000002"),
)
PRINCIPAL_C = AuthPrincipal(
    tenant_id=PRINCIPAL_A.tenant_id,
    user_id=UUID("20000000-0000-0000-0000-000000000003"),
)


class SecurityExecutor:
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
                    "change_rate": Decimal("0.1111"),
                }
            ],
            1.0,
        )

    def health(self):
        return True


def security_app():
    return create_app(
        SecurityExecutor(),
        authenticator=StaticBearerAuthenticator.from_plaintext(
            {TOKEN_A: PRINCIPAL_A, TOKEN_B: PRINCIPAL_B, TOKEN_C: PRINCIPAL_C}
        ),
        cursor_codec=CursorCodec(b"security-test-cursor-secret-32-bytes"),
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


def analyze(app, question="2026年8月GMV是多少", session_id=None, token=TOKEN_A):
    body = {"question": question}
    if session_id is not None:
        body["session_id"] = session_id
    return send(app, "POST", "/api/v1/agent/analyze", token, json=body)


def test_all_business_endpoints_require_valid_bearer_authentication():
    app = security_app()

    missing = send(app, "GET", "/api/v1/semantic/metrics", token=None)
    invalid = send(app, "GET", "/api/v1/semantic/metrics", token="invalid-token-value")
    valid = send(app, "GET", "/api/v1/semantic/metrics")
    missing_job = send(
        app,
        "POST",
        "/api/v1/agent/jobs",
        token=None,
        json={"question": "2026年8月GMV是多少"},
    )
    missing_history = send(app, "GET", "/api/v1/agent/runs", token=None)
    missing_favorites = send(app, "GET", "/api/v1/agent/favorites", token=None)
    missing_subscriptions = send(app, "GET", "/api/v1/anomaly-subscriptions", token=None)

    assert (
        missing.status_code
        == invalid.status_code
        == missing_job.status_code
        == missing_history.status_code
        == missing_favorites.status_code
        == missing_subscriptions.status_code
        == 401
    )
    assert missing.headers["www-authenticate"] == "Bearer"
    assert valid.status_code == 200


def test_unconfigured_authentication_fails_closed():
    app = create_app(
        SecurityExecutor(),
        authenticator=StaticBearerAuthenticator({}),
        cursor_codec=CursorCodec(b"security-test-cursor-secret-32-bytes"),
    )

    response = send(app, "GET", "/api/v1/semantic/metrics")

    assert response.status_code == 503
    assert response.json()["detail"] == "API authentication is not configured"


def test_token_registry_loads_server_owned_identity_and_rejects_invalid_config(monkeypatch):
    monkeypatch.setenv(
        "INSIGHTFLOW_AUTH_TOKENS",
        '[{"token":"environment-token-with-32-characters",'
        '"tenant_id":"10000000-0000-0000-0000-000000000009",'
        '"user_id":"20000000-0000-0000-0000-000000000009"}]',
    )
    authenticator = StaticBearerAuthenticator.from_environment()
    principal = authenticator.authenticate("environment-token-with-32-characters")
    assert str(principal.tenant_id) == "10000000-0000-0000-0000-000000000009"

    monkeypatch.setenv("INSIGHTFLOW_AUTH_TOKENS", "{}")
    with pytest.raises(AuthenticationConfigurationError, match="invalid INSIGHTFLOW_AUTH_TOKENS"):
        StaticBearerAuthenticator.from_environment()


def test_builtin_server_disables_access_logs(monkeypatch):
    captured = {}
    monkeypatch.setattr(api_module.uvicorn, "run", lambda *args, **kwargs: captured.update(kwargs))

    api_module.run()

    assert captured["access_log"] is False


def test_cross_tenant_and_cross_user_access_are_indistinguishable_from_missing_resources():
    app = security_app()
    first = analyze(app).json()
    session_id = first["session_id"]
    analysis_id = first["analysis_id"]

    for token in (TOKEN_B, TOKEN_C):
        assert analyze(app, "那7月呢", session_id, token).status_code == 404
        assert send(app, "GET", f"/api/v1/agent/runs/{analysis_id}", token).status_code == 404
        assert (
            send(app, "GET", f"/api/v1/agent/sessions/{session_id}/runs", token).status_code
            == 404
        )
        feedback = send(
            app,
            "POST",
            f"/api/v1/agent/runs/{analysis_id}/feedback",
            token,
            headers={"Idempotency-Key": "feedback:foreign:001"},
            json={"rating": 1},
        )
        assert feedback.status_code == 404


def test_analysis_jobs_enforce_owner_isolation_and_session_ownership():
    app = security_app()
    try:
        session = analyze(app).json()["session_id"]
        accepted = send(
            app,
            "POST",
            "/api/v1/agent/jobs",
            json={"question": "2026年8月GMV是多少", "session_id": session},
        )
        assert accepted.status_code == 202
        job_id = accepted.json()["job_id"]

        for token in (TOKEN_B, TOKEN_C):
            assert send(app, "GET", f"/api/v1/agent/jobs/{job_id}", token).status_code == 404
            assert (
                send(app, "POST", f"/api/v1/agent/jobs/{job_id}/cancel", token).status_code
                == 404
            )
            assert (
                send(app, "POST", f"/api/v1/agent/jobs/{job_id}/retry", token).status_code
                == 404
            )
            inherited = send(
                app,
                "POST",
                "/api/v1/agent/jobs",
                token,
                json={"question": "那7月呢", "session_id": session},
            )
            assert inherited.status_code == 404
    finally:
        app.state.job_manager.shutdown()


def test_run_history_uses_actor_bound_tamper_proof_cursor_pagination():
    app = security_app()
    first = analyze(app).json()
    analyze(app, "那7月呢", first["session_id"])
    analyze(app, "那6月呢", first["session_id"])

    page_one = send(
        app,
        "GET",
        f"/api/v1/agent/sessions/{first['session_id']}/runs?limit=2",
    ).json()
    assert [item["turn_index"] for item in page_one["items"]] == [3, 2]
    assert page_one["next_cursor"]
    assert (
        send(
            app,
            "GET",
            f"/api/v1/agent/sessions/{first['session_id']}/runs"
            f"?cursor={page_one['next_cursor']}",
            TOKEN_B,
        ).status_code
        == 404
    )

    page_two = send(
        app,
        "GET",
        f"/api/v1/agent/sessions/{first['session_id']}/runs?limit=2"
        f"&cursor={page_one['next_cursor']}",
    ).json()
    assert [item["turn_index"] for item in page_two["items"]] == [1]
    assert page_two["next_cursor"] is None

    tampered = page_one["next_cursor"][:-1] + ("A" if page_one["next_cursor"][-1] != "A" else "B")
    response = send(
        app,
        "GET",
        f"/api/v1/agent/sessions/{first['session_id']}/runs?cursor={tampered}",
    )
    assert response.status_code == 400


def test_feedback_is_idempotent_and_conflicting_reuse_is_rejected():
    app = security_app()
    run = analyze(app).json()
    path = f"/api/v1/agent/runs/{run['analysis_id']}/feedback"
    headers = {"Idempotency-Key": "feedback:idempotent:001"}

    first = send(app, "POST", path, headers=headers, json={"rating": 1, "comment": "准确"})
    replay = send(app, "POST", path, headers=headers, json={"rating": 1, "comment": "准确"})
    conflict = send(app, "POST", path, headers=headers, json={"rating": -1, "comment": "不准确"})
    invalid = send(
        app,
        "POST",
        path,
        headers={"Idempotency-Key": "short"},
        json={"rating": 1},
    )

    assert first.status_code == replay.status_code == 200
    assert first.json()["feedback_id"] == replay.json()["feedback_id"]
    assert conflict.status_code == 409
    assert invalid.status_code == 400


def test_sensitive_values_are_masked_from_responses_storage_and_logs(caplog):
    app = security_app()
    email = "owner@example.com"
    phone = "13800138000"
    secret = "sk-super-secret-value-123456"
    question = f"2026年8月GMV是多少，联系人 {email} {phone}"

    response = analyze(app, question).json()
    stored = send(app, "GET", f"/api/v1/agent/runs/{response['analysis_id']}").json()
    feedback = send(
        app,
        "POST",
        f"/api/v1/agent/runs/{response['analysis_id']}/feedback",
        headers={"Idempotency-Key": "feedback:privacy:001"},
        json={
            "rating": 1,
            "comment": f"联系 {email}",
            "correction": {"api_key": secret, "owner": phone},
        },
    ).json()

    serialized = str((response, stored, feedback, caplog.text))
    assert email not in serialized
    assert phone not in serialized
    assert secret not in serialized
    assert "[REDACTED_EMAIL]" in response["question"]
    assert feedback["correction"]["api_key"] == "[REDACTED]"


def test_retention_policy_purges_expired_session_run_and_feedback():
    app = security_app()
    run = analyze(app).json()
    send(
        app,
        "POST",
        f"/api/v1/agent/runs/{run['analysis_id']}/feedback",
        headers={"Idempotency-Key": "feedback:retention:001"},
        json={"rating": 1},
    )

    result = app.state.agent_store.purge_expired(datetime.now(UTC) + timedelta(days=181))

    assert (result.sessions, result.runs, result.feedback) == (1, 1, 1)
    assert send(app, "GET", f"/api/v1/agent/runs/{run['analysis_id']}").status_code == 404
