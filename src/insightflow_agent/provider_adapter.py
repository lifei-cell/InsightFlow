from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import uuid4

import httpx

RATE_LIMIT_HEADERS = (
    "x-ratelimit-limit-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
)


class ProviderTransportError(RuntimeError):
    """Raised when the provider cannot be reached or decoded."""


@dataclass(frozen=True)
class AdapterResponse:
    status_code: int
    payload: dict[str, Any]
    request_id: str | None
    client_request_id: str
    rate_limits: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterHealth:
    status: Literal["ok", "unavailable", "rejected"]
    checked_at: datetime
    duration_ms: float
    request_id: str | None = None
    model_available: bool | None = None
    reason: str | None = None


class OpenAICompatibleProviderAdapter(Protocol):
    provider_id: str

    def create_response(self, payload: dict[str, Any], timeout_seconds: float) -> AdapterResponse: ...

    def health(self, model_id: str, timeout_seconds: float) -> AdapterHealth: ...


class HttpOpenAICompatibleProviderAdapter:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        provider_id: str = "openai-compatible",
        client: httpx.Client | None = None,
    ):
        if not api_key:
            raise ValueError("provider API key must not be empty")
        self.provider_id = provider_id
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "InsightFlow/0.6",
        }
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"),
        )

    def create_response(self, payload: dict[str, Any], timeout_seconds: float) -> AdapterResponse:
        client_request_id = str(uuid4())
        try:
            response = self._client.post(
                "/v1/responses",
                json=payload,
                timeout=timeout_seconds,
                headers={**self._headers, "X-Client-Request-Id": client_request_id},
            )
            decoded = response.json() if response.content else {}
        except (httpx.RequestError, ValueError) as exc:
            raise ProviderTransportError("provider_transport_error") from exc
        if not isinstance(decoded, dict):
            raise ProviderTransportError("provider_invalid_json")
        return AdapterResponse(
            status_code=response.status_code,
            payload=decoded,
            request_id=response.headers.get("x-request-id"),
            client_request_id=client_request_id,
            rate_limits={
                name: response.headers[name] for name in RATE_LIMIT_HEADERS if name in response.headers
            },
        )

    def health(self, model_id: str, timeout_seconds: float) -> AdapterHealth:
        started = time.perf_counter()
        try:
            response = self._client.get(
                "/v1/models",
                timeout=timeout_seconds,
                headers=self._headers,
            )
            decoded = response.json() if response.content else {}
        except (httpx.RequestError, ValueError):
            return AdapterHealth(
                status="unavailable",
                checked_at=datetime.now(UTC),
                duration_ms=(time.perf_counter() - started) * 1000,
                reason="provider_transport_error",
            )
        model_available = None
        if isinstance(decoded, dict) and isinstance(decoded.get("data"), list):
            model_available = any(
                isinstance(item, dict) and item.get("id") == model_id for item in decoded["data"]
            )
        return AdapterHealth(
            status="ok" if response.is_success else "rejected",
            checked_at=datetime.now(UTC),
            duration_ms=(time.perf_counter() - started) * 1000,
            request_id=response.headers.get("x-request-id"),
            model_available=model_available,
            reason=None if response.is_success else f"provider_http_{response.status_code}",
        )
