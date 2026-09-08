from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml

from insightflow_data.config import ROOT

from .pricing import ModelPricing
from .provider_adapter import (
    AdapterHealth,
    AdapterResponse,
    OpenAICompatibleProviderAdapter,
    ProviderTransportError,
)
from .provider_audit import (
    JsonLinesProviderAuditSink,
    NullProviderAuditSink,
    ProviderAuditEvent,
    ProviderAuditSink,
)
from .provider_controls import CircuitBreaker, RequestBudget, TokenBucketRateLimiter

DEFAULT_GOVERNANCE_CONFIG = ROOT / "config" / "provider_governance.yaml"
LOGGER = logging.getLogger(__name__)


class ProviderGovernanceError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


@dataclass(frozen=True)
class ProviderGovernancePolicy:
    version: int
    egress_enabled: bool
    max_output_tokens: int
    requests_per_minute: float
    burst: int
    circuit_failure_threshold: int
    circuit_recovery_seconds: float
    budget_window_seconds: float
    budget_max_requests: int
    budget_max_cost_usd: Decimal
    budget_reservation_cost_usd: Decimal
    cost_alert_ratio: Decimal
    health_ttl_seconds: float
    audit_path: Path | None

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("governance version must be positive")
        if not 1 <= self.max_output_tokens <= 100000:
            raise ValueError("max output tokens must be between 1 and 100000")
        if self.requests_per_minute <= 0 or self.burst < 1:
            raise ValueError("provider rate limits must be positive")
        if self.circuit_failure_threshold < 1 or self.circuit_recovery_seconds <= 0:
            raise ValueError("circuit breaker bounds must be positive")
        if self.budget_window_seconds <= 0 or self.budget_max_requests < 1:
            raise ValueError("provider budget bounds must be positive")
        if self.budget_max_cost_usd <= 0 or self.budget_reservation_cost_usd <= 0:
            raise ValueError("provider cost budget must be positive")
        if self.budget_reservation_cost_usd > self.budget_max_cost_usd:
            raise ValueError("reservation cost must not exceed the cost budget")
        if not Decimal("0") < self.cost_alert_ratio <= Decimal("1"):
            raise ValueError("cost alert ratio must be between 0 and 1")
        if self.health_ttl_seconds <= 0:
            raise ValueError("health TTL must be positive")


def load_governance_policy(
    path: Path = DEFAULT_GOVERNANCE_CONFIG,
) -> ProviderGovernancePolicy:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    request = payload["request"]
    rate = payload["rate_limit"]
    circuit = payload["circuit_breaker"]
    budget = payload["budget"]
    audit = payload["audit"]
    audit_path = os.getenv("INSIGHTFLOW_LLM_AUDIT_PATH", str(audit["path"]))
    return ProviderGovernancePolicy(
        version=int(payload["version"]),
        egress_enabled=_env_bool("INSIGHTFLOW_LLM_EGRESS_ENABLED", bool(payload["egress_enabled"])),
        max_output_tokens=int(os.getenv("INSIGHTFLOW_LLM_MAX_OUTPUT_TOKENS", request["max_output_tokens"])),
        requests_per_minute=float(
            os.getenv("INSIGHTFLOW_LLM_REQUESTS_PER_MINUTE", rate["requests_per_minute"])
        ),
        burst=int(os.getenv("INSIGHTFLOW_LLM_RATE_LIMIT_BURST", rate["burst"])),
        circuit_failure_threshold=int(
            os.getenv("INSIGHTFLOW_LLM_CIRCUIT_FAILURE_THRESHOLD", circuit["failure_threshold"])
        ),
        circuit_recovery_seconds=float(
            os.getenv("INSIGHTFLOW_LLM_CIRCUIT_RECOVERY_SECONDS", circuit["recovery_seconds"])
        ),
        budget_window_seconds=float(
            os.getenv("INSIGHTFLOW_LLM_BUDGET_WINDOW_SECONDS", budget["window_seconds"])
        ),
        budget_max_requests=int(os.getenv("INSIGHTFLOW_LLM_BUDGET_MAX_REQUESTS", budget["max_requests"])),
        budget_max_cost_usd=Decimal(
            os.getenv("INSIGHTFLOW_LLM_BUDGET_MAX_COST_USD", str(budget["max_cost_usd"]))
        ),
        budget_reservation_cost_usd=Decimal(
            os.getenv(
                "INSIGHTFLOW_LLM_BUDGET_RESERVATION_USD",
                str(budget["reservation_cost_usd"]),
            )
        ),
        cost_alert_ratio=Decimal(
            os.getenv("INSIGHTFLOW_LLM_COST_ALERT_RATIO", str(payload["cost_alert_ratio"]))
        ),
        health_ttl_seconds=float(
            os.getenv("INSIGHTFLOW_LLM_HEALTH_TTL_SECONDS", payload["health_ttl_seconds"])
        ),
        audit_path=(
            ROOT / audit_path
            if bool(audit["enabled"]) and audit_path and not Path(audit_path).is_absolute()
            else Path(audit_path)
            if bool(audit["enabled"]) and audit_path
            else None
        ),
    )


class GovernedOpenAICompatibleAdapter:
    def __init__(
        self,
        adapter: OpenAICompatibleProviderAdapter,
        *,
        model_id: str,
        model_version: str,
        pricing: ModelPricing | None,
        policy: ProviderGovernancePolicy,
        audit_sink: ProviderAuditSink | None = None,
        prompt_hash: str | None = None,
        catalog_hash: str | None = None,
        clock=time.monotonic,
    ):
        self.provider_id = adapter.provider_id
        self._adapter = adapter
        self._model_id = model_id
        self._model_version = model_version
        self._pricing = pricing
        if pricing is not None and pricing.currency != "USD":
            raise ValueError("provider budget currently requires USD pricing")
        self._policy = policy
        self._audit = audit_sink or (
            JsonLinesProviderAuditSink(policy.audit_path)
            if policy.audit_path is not None
            else NullProviderAuditSink()
        )
        self._prompt_hash = prompt_hash
        self._catalog_hash = catalog_hash
        self._clock = clock
        self._rate_limiter = TokenBucketRateLimiter(policy.requests_per_minute, policy.burst, clock)
        self._circuit = CircuitBreaker(
            policy.circuit_failure_threshold,
            policy.circuit_recovery_seconds,
            clock,
        )
        self._budget = RequestBudget(
            window_seconds=policy.budget_window_seconds,
            max_requests=policy.budget_max_requests,
            max_cost=policy.budget_max_cost_usd,
            reservation=policy.budget_reservation_cost_usd,
            clock=clock,
        )
        self._health: AdapterHealth | None = None
        self._health_checked_at = 0.0
        self._health_lock = threading.Lock()

    def create_response(self, payload: dict[str, Any], timeout_seconds: float) -> AdapterResponse:
        payload = {**payload, "max_output_tokens": self._policy.max_output_tokens}
        payload_hash = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if not self._policy.egress_enabled:
            self._blocked("provider_egress_disabled", payload_hash)
        if not self._rate_limiter.allow():
            self._blocked("provider_rate_limited", payload_hash)
        if not self._circuit.allow():
            self._blocked("provider_circuit_open", payload_hash)
        if not self._budget.reserve():
            self._circuit.cancel_probe()
            self._blocked("provider_budget_exhausted", payload_hash)
        started = time.perf_counter()
        try:
            response = self._adapter.create_response(payload, timeout_seconds)
        except ProviderTransportError:
            self._budget.settle(Decimal("0"))
            self._circuit.failure()
            self._record(
                event_type="response",
                outcome="transport_error",
                reason="provider_transport_error",
                payload_hash=payload_hash,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise
        if response.status_code >= 500:
            self._circuit.failure()
        else:
            self._circuit.success()
        usage = _usage(response.payload)
        cost = (
            self._pricing.estimate(
                input_tokens=usage[0],
                cached_input_tokens=usage[1],
                output_tokens=usage[2],
            )
            if self._pricing is not None
            else None
        )
        ratio, candidate_alert = self._budget.settle(cost)
        duration_ms = (time.perf_counter() - started) * 1000
        self._record(
            event_type="response",
            outcome="success" if response.status_code < 400 else "rejected",
            status_code=response.status_code,
            request_id=response.request_id,
            client_request_id=response.client_request_id,
            payload_hash=payload_hash,
            duration_ms=duration_ms,
            usage=usage,
            cost=cost,
            rate_limits=response.rate_limits,
        )
        if candidate_alert and ratio >= self._policy.cost_alert_ratio:
            self._budget.mark_alerted()
            LOGGER.warning(
                "provider cost alert provider=%s model=%s budget_ratio=%.6f",
                self.provider_id,
                self._model_id,
                float(ratio),
            )
            self._record(
                event_type="cost_alert",
                outcome="threshold_exceeded",
                reason=f"budget_ratio={float(ratio):.6f}",
            )
        return response

    def health(self, model_id: str, timeout_seconds: float) -> AdapterHealth:
        now = self._clock()
        if not self._policy.egress_enabled:
            return AdapterHealth(
                status="unavailable",
                checked_at=_utc_now(),
                duration_ms=0,
                reason="provider_egress_disabled",
            )
        with self._health_lock:
            if (
                self._health is not None
                and now - self._health_checked_at < self._policy.health_ttl_seconds
            ):
                return self._health
            health = self._adapter.health(model_id, timeout_seconds)
            self._health = health
            self._health_checked_at = now
            self._record(
                event_type="health",
                outcome=health.status,
                reason=health.reason,
                request_id=health.request_id,
                duration_ms=health.duration_ms,
            )
            return health

    def snapshot(self) -> dict[str, Any]:
        return {
            "policy_version": self._policy.version,
            "egress_enabled": self._policy.egress_enabled,
            "circuit_state": self._circuit.state(),
            "budget": self._budget.snapshot(),
        }

    def _blocked(self, reason: str, payload_hash: str) -> None:
        self._record(event_type="blocked", outcome="blocked", reason=reason, payload_hash=payload_hash)
        raise ProviderGovernanceError(reason)

    def _record(
        self,
        *,
        event_type: Literal["response", "blocked", "health", "cost_alert"],
        outcome: str,
        status_code: int | None = None,
        reason: str | None = None,
        request_id: str | None = None,
        client_request_id: str | None = None,
        payload_hash: str | None = None,
        duration_ms: float | None = None,
        usage: tuple[int, int, int, int] = (0, 0, 0, 0),
        cost: Decimal | None = None,
        rate_limits: dict[str, str] | None = None,
    ) -> None:
        self._audit.record(
            ProviderAuditEvent(
                provider_id=self.provider_id,
                model_id=self._model_id,
                model_version=self._model_version,
                event_type=event_type,
                outcome=outcome,
                status_code=status_code,
                reason=reason,
                request_id=request_id,
                client_request_id=client_request_id,
                payload_hash=payload_hash,
                prompt_hash=self._prompt_hash,
                catalog_hash=self._catalog_hash,
                duration_ms=duration_ms,
                input_tokens=usage[0],
                cached_input_tokens=usage[1],
                output_tokens=usage[2],
                total_tokens=usage[3],
                estimated_cost_usd=float(cost) if cost is not None else None,
                rate_limits=rate_limits or {},
            )
        )


def _usage(payload: dict[str, Any]) -> tuple[int, int, int, int]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return (0, 0, 0, 0)
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0

    def count(value: Any) -> int:
        return value if isinstance(value, int) and value >= 0 else 0

    input_tokens = count(usage.get("input_tokens"))
    output_tokens = count(usage.get("output_tokens"))
    return (
        input_tokens,
        min(count(cached), input_tokens),
        output_tokens,
        count(usage.get("total_tokens")) or input_tokens + output_tokens,
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)
