from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

import httpx

from insightflow_query.catalog import SemanticCatalog

from .intent_contract import (
    ClarificationCandidate,
    IntentProviderOutput,
    ResolvedIntentCandidate,
    intent_schema,
    semantic_contract,
)
from .models import AnalysisIntent
from .provider_adapter import (
    AdapterHealth,
    HttpOpenAICompatibleProviderAdapter,
    OpenAICompatibleProviderAdapter,
    ProviderTransportError,
)
from .provider_governance import ProviderGovernanceError


@dataclass(frozen=True)
class IntentProviderUsage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class IntentProviderResult:
    candidate: ResolvedIntentCandidate | ClarificationCandidate
    attempts: int
    duration_ms: float
    usage: IntentProviderUsage = field(default_factory=IntentProviderUsage)
    request_id: str | None = None
    client_request_id: str | None = None
    rate_limits: dict[str, str] = field(default_factory=dict)


class IntentProviderError(RuntimeError):
    def __init__(self, code: str, attempts: int):
        super().__init__(code)
        self.code = code
        self.attempts = attempts


class StructuredIntentProvider(Protocol):
    provider_id: str
    model_id: str
    model_version: str

    def generate(
        self,
        question: str,
        as_of: date | None,
        context: AnalysisIntent | None,
    ) -> IntentProviderResult: ...


class OpenAIResponsesIntentProvider:
    provider_id = "openai-responses"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_id: str,
        model_version: str,
        catalog: SemanticCatalog,
        prompt: str,
        timeout_seconds: float = 2.0,
        max_attempts: int = 3,
        base_url: str = "https://api.openai.com",
        client: httpx.Client | None = None,
        adapter: OpenAICompatibleProviderAdapter | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if adapter is None and not api_key:
            raise ValueError("provider API key must not be empty")
        if not 0.1 <= timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be between 0.1 and 30")
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        self.model_id = model_id
        self.model_version = model_version
        self._max_attempts = max_attempts
        self._timeout_seconds = timeout_seconds
        self._sleeper = sleeper
        self._prompt = prompt
        self._contract = semantic_contract(catalog)
        self._schema = intent_schema(catalog)
        self._adapter = adapter or HttpOpenAICompatibleProviderAdapter(
            api_key=api_key or "",
            base_url=base_url,
            provider_id="openai-compatible",
            client=client,
        )

    def generate(
        self,
        question: str,
        as_of: date | None,
        context: AnalysisIntent | None,
    ) -> IntentProviderResult:
        started = time.perf_counter()
        payload = self._payload(question, as_of, context)
        last_code = "provider_unavailable"
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._adapter.create_response(payload, self._timeout_seconds)
            except ProviderGovernanceError as exc:
                raise IntentProviderError(exc.code, attempt) from exc
            except ProviderTransportError:
                last_code = "provider_timeout_or_network"
            else:
                if response.status_code == 429 or response.status_code >= 500:
                    last_code = "provider_transient_error"
                elif response.status_code >= 400:
                    raise IntentProviderError("provider_request_rejected", attempt)
                else:
                    response_payload = response.payload
                    try:
                        candidate = IntentProviderOutput.model_validate_json(
                            self._extract_output_text(response_payload)
                        ).to_candidate()
                    except (AttributeError, KeyError, TypeError, ValueError):
                        last_code = "provider_invalid_output"
                    else:
                        return IntentProviderResult(
                            candidate=candidate,
                            attempts=attempt,
                            duration_ms=(time.perf_counter() - started) * 1000,
                            usage=self._extract_usage(response_payload),
                            request_id=response.request_id,
                            client_request_id=response.client_request_id,
                            rate_limits=response.rate_limits,
                        )
            if attempt < self._max_attempts:
                self._sleeper(min(0.1 * (2 ** (attempt - 1)), 0.5))
        raise IntentProviderError(last_code, self._max_attempts)

    def health(self) -> AdapterHealth:
        return self._adapter.health(self.model_id, min(self._timeout_seconds, 5.0))

    def governance_snapshot(self) -> dict[str, Any] | None:
        snapshot = getattr(self._adapter, "snapshot", None)
        return snapshot() if callable(snapshot) else None

    def _payload(
        self,
        question: str,
        as_of: date | None,
        context: AnalysisIntent | None,
    ) -> dict[str, Any]:
        user_input = {
            "question": question,
            "as_of": as_of.isoformat() if as_of else None,
            "previous_intent": context.model_dump(mode="json") if context else None,
            "semantic_contract": self._contract,
        }
        return {
            "model": self.model_id,
            "store": False,
            "input": [
                {"role": "system", "content": self._prompt},
                {
                    "role": "user",
                    "content": json.dumps(user_input, ensure_ascii=False, separators=(",", ":")),
                },
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "analysis_intent_candidate",
                    "strict": True,
                    "schema": self._schema,
                }
            },
        }

    @staticmethod
    def _extract_output_text(payload: dict[str, Any]) -> str:
        for item in payload.get("output", []):
            for content in item.get("content", []):
                if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                    return content["text"]
                if content.get("type") == "refusal":
                    raise ValueError("provider refusal")
        raise ValueError("provider output text is missing")

    @staticmethod
    def _extract_usage(payload: dict[str, Any]) -> IntentProviderUsage:
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return IntentProviderUsage()
        details = usage.get("input_tokens_details")
        cached_tokens = details.get("cached_tokens", 0) if isinstance(details, dict) else 0

        def token_count(value: Any) -> int:
            return value if isinstance(value, int) and value >= 0 else 0

        input_tokens = token_count(usage.get("input_tokens"))
        output_tokens = token_count(usage.get("output_tokens"))
        return IntentProviderUsage(
            input_tokens=input_tokens,
            cached_input_tokens=min(token_count(cached_tokens), input_tokens),
            output_tokens=output_tokens,
            total_tokens=token_count(usage.get("total_tokens")) or input_tokens + output_tokens,
        )
