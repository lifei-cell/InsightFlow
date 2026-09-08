from __future__ import annotations

import httpx

from insightflow_agent.provider_adapter import HttpOpenAICompatibleProviderAdapter


def test_compatible_adapter_propagates_trace_and_rate_limit_metadata():
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers["Authorization"]
        captured["client_request_id"] = request.headers["X-Client-Request-Id"]
        return httpx.Response(
            200,
            json={"output": []},
            headers={
                "x-request-id": "req-provider-1",
                "x-ratelimit-remaining-requests": "42",
            },
        )

    adapter = HttpOpenAICompatibleProviderAdapter(
        api_key="private-key",
        base_url="https://provider.test",
        provider_id="compatible-vendor",
        client=httpx.Client(
            base_url="https://provider.test",
            transport=httpx.MockTransport(handler),
        ),
    )

    response = adapter.create_response({"model": "model-a"}, 1.0)

    assert captured["authorization"] == "Bearer private-key"
    assert captured["client_request_id"] == response.client_request_id
    assert response.request_id == "req-provider-1"
    assert response.rate_limits == {"x-ratelimit-remaining-requests": "42"}


def test_compatible_adapter_health_checks_model_availability():
    adapter = HttpOpenAICompatibleProviderAdapter(
        api_key="private-key",
        base_url="https://provider.test",
        client=httpx.Client(
            base_url="https://provider.test",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={"data": [{"id": "model-a"}]},
                    headers={"x-request-id": "health-1"},
                )
            ),
        ),
    )

    health = adapter.health("model-a", 1.0)

    assert health.status == "ok"
    assert health.model_available is True
    assert health.request_id == "health-1"
