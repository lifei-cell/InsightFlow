from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from insightflow_agent.pricing import ModelPricing
from insightflow_agent.provider_adapter import AdapterHealth, AdapterResponse, ProviderTransportError
from insightflow_agent.provider_audit import InMemoryProviderAuditSink
from insightflow_agent.provider_governance import (
    GovernedOpenAICompatibleAdapter,
    ProviderGovernanceError,
    ProviderGovernancePolicy,
)


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


class FakeAdapter:
    provider_id = "vendor-a"

    def __init__(self, responses: list[AdapterResponse | Exception] | None = None):
        self.responses = responses or []
        self.calls = 0
        self.health_calls = 0

    def create_response(self, payload: dict[str, Any], timeout_seconds: float) -> AdapterResponse:
        self.calls += 1
        result = self.responses.pop(0) if self.responses else _response()
        if isinstance(result, Exception):
            raise result
        return result

    def health(self, model_id: str, timeout_seconds: float) -> AdapterHealth:
        from datetime import UTC, datetime

        self.health_calls += 1
        return AdapterHealth("ok", datetime.now(UTC), 1.0, model_available=True)


def _response(status: int = 200, *, tokens: int = 1000) -> AdapterResponse:
    return AdapterResponse(
        status_code=status,
        payload={
            "usage": {
                "input_tokens": tokens,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": tokens,
                "total_tokens": tokens * 2,
            }
        },
        request_id="provider-request",
        client_request_id="client-request",
        rate_limits={"x-ratelimit-remaining-requests": "9"},
    )


def _policy(**overrides: Any) -> ProviderGovernancePolicy:
    values: dict[str, Any] = {
        "version": 1,
        "egress_enabled": True,
        "max_output_tokens": 600,
        "requests_per_minute": 6000,
        "burst": 10,
        "circuit_failure_threshold": 2,
        "circuit_recovery_seconds": 30.0,
        "budget_window_seconds": 3600.0,
        "budget_max_requests": 10,
        "budget_max_cost_usd": Decimal("10"),
        "budget_reservation_cost_usd": Decimal("0.01"),
        "cost_alert_ratio": Decimal("0.8"),
        "health_ttl_seconds": 30.0,
        "audit_path": None,
    }
    values.update(overrides)
    return ProviderGovernancePolicy(**values)


def _pricing() -> ModelPricing:
    return ModelPricing(
        model_id="model-a",
        version=1,
        currency="USD",
        as_of="2026-09-08",
        source="test",
        pricing_tier=None,
        input_per_million=Decimal("1"),
        cached_input_per_million=Decimal("0.1"),
        output_per_million=Decimal("2"),
    )


def _governed(
    adapter: FakeAdapter,
    policy: ProviderGovernancePolicy,
    audit: InMemoryProviderAuditSink,
    clock: Clock,
) -> GovernedOpenAICompatibleAdapter:
    return GovernedOpenAICompatibleAdapter(
        adapter,
        model_id="model-a",
        model_version="snapshot-a",
        pricing=_pricing(),
        policy=policy,
        audit_sink=audit,
        prompt_hash="prompt-hash",
        catalog_hash="catalog-hash",
        clock=clock,
    )


def test_egress_switch_fails_closed_and_audits_only_hashes():
    adapter = FakeAdapter()
    audit = InMemoryProviderAuditSink()
    governed = _governed(adapter, _policy(egress_enabled=False), audit, Clock())
    payload = {"input": "customer@example.com", "api_key": "must-not-be-audited"}

    with pytest.raises(ProviderGovernanceError, match="provider_egress_disabled"):
        governed.create_response(payload, 1.0)

    assert adapter.calls == 0
    serialized = audit.events[0].as_json()
    assert audit.events[0].event_type == "blocked"
    assert audit.events[0].payload_hash
    assert "customer@example.com" not in serialized
    assert "must-not-be-audited" not in serialized


def test_request_output_budget_is_forced_before_transport():
    captured: list[dict[str, Any]] = []

    class CapturingAdapter(FakeAdapter):
        def create_response(self, payload: dict[str, Any], timeout_seconds: float) -> AdapterResponse:
            captured.append(payload)
            return super().create_response(payload, timeout_seconds)

    governed = _governed(
        CapturingAdapter(),
        _policy(max_output_tokens=321),
        InMemoryProviderAuditSink(),
        Clock(),
    )

    governed.create_response({"max_output_tokens": 9999}, 1.0)

    assert captured[0]["max_output_tokens"] == 321


def test_rate_limit_and_request_budget_block_before_transport():
    rate_adapter = FakeAdapter()
    rate_audit = InMemoryProviderAuditSink()
    rate = _governed(
        rate_adapter,
        _policy(requests_per_minute=1, burst=1),
        rate_audit,
        Clock(),
    )
    rate.create_response({}, 1.0)
    with pytest.raises(ProviderGovernanceError, match="provider_rate_limited"):
        rate.create_response({}, 1.0)
    assert rate_adapter.calls == 1

    budget_adapter = FakeAdapter()
    budget = _governed(
        budget_adapter,
        _policy(budget_max_requests=1),
        InMemoryProviderAuditSink(),
        Clock(),
    )
    budget.create_response({}, 1.0)
    with pytest.raises(ProviderGovernanceError, match="provider_budget_exhausted"):
        budget.create_response({}, 1.0)
    assert budget_adapter.calls == 1


def test_circuit_breaker_opens_then_recovers_half_open_probe():
    clock = Clock()
    adapter = FakeAdapter([ProviderTransportError("down"), ProviderTransportError("down"), _response()])
    governed = _governed(adapter, _policy(), InMemoryProviderAuditSink(), clock)

    for _ in range(2):
        with pytest.raises(ProviderTransportError):
            governed.create_response({}, 1.0)
    with pytest.raises(ProviderGovernanceError, match="provider_circuit_open"):
        governed.create_response({}, 1.0)
    assert adapter.calls == 2

    clock.value = 31.0
    assert governed.create_response({}, 1.0).status_code == 200
    assert governed.snapshot()["circuit_state"] == "closed"


def test_cost_alert_emits_once_and_health_is_cached():
    clock = Clock()
    adapter = FakeAdapter([_response(tokens=1000), _response(tokens=1000)])
    audit = InMemoryProviderAuditSink()
    governed = _governed(
        adapter,
        _policy(
            budget_max_cost_usd=Decimal("0.004"),
            budget_reservation_cost_usd=Decimal("0.001"),
            cost_alert_ratio=Decimal("0.5"),
        ),
        audit,
        clock,
    )

    governed.create_response({}, 1.0)
    governed.health("model-a", 1.0)
    governed.health("model-a", 1.0)

    assert [event.event_type for event in audit.events].count("cost_alert") == 1
    assert adapter.health_calls == 1
    assert governed.snapshot()["budget"]["spent_usd"] == pytest.approx(0.003)
