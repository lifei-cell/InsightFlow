from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from insightflow_agent.intent_contract import (
    CandidateFilter,
    CandidateTimeRange,
    ClarificationCandidate,
    IntentProviderOutput,
    ResolvedIntentCandidate,
)
from insightflow_agent.intent_provider import (
    IntentProviderError,
    IntentProviderResult,
    OpenAIResponsesIntentProvider,
)
from insightflow_agent.intent_resolver import HybridIntentResolver, build_intent_resolver
from insightflow_agent.models import AgentRequest
from insightflow_agent.parser import NaturalLanguageIntentParser
from insightflow_agent.provider_adapter import AdapterHealth
from insightflow_agent.provider_audit import InMemoryProviderAuditSink
from insightflow_agent.provider_governance import ProviderGovernancePolicy
from insightflow_query.catalog import SemanticCatalog


def _candidate(metric_id: str = "gmv") -> dict:
    return {
        "status": "resolved",
        "code": None,
        "kind": "query",
        "metric_ids": [metric_id],
        "dimensions": [],
        "current": {"start": "2026-08-01", "end": "2026-08-31"},
        "baseline": None,
        "filters": [],
        "change_direction": "absolute",
        "sort_direction": "desc",
    }


def _response(candidate: dict, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(candidate)}],
                }
            ],
            "usage": {
                "input_tokens": 120,
                "input_tokens_details": {"cached_tokens": 20},
                "output_tokens": 30,
                "total_tokens": 150,
            },
        },
    )


def _provider(handler, *, max_attempts: int = 3, sleeper=lambda _: None):
    catalog = SemanticCatalog.load()
    client = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="https://provider.test",
    )
    return OpenAIResponsesIntentProvider(
        api_key="test-key",
        model_id="intent-model",
        model_version="2026-09-01",
        catalog=catalog,
        prompt="Return only the typed intent candidate.",
        timeout_seconds=0.2,
        max_attempts=max_attempts,
        client=client,
        sleeper=sleeper,
    )


def test_candidate_contract_rejects_executable_output_fields():
    candidate = _candidate()
    candidate["sql"] = "select 1"

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        IntentProviderOutput.model_validate(candidate)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"start": "2026-08-31", "end": "2026-08-01"}, "must not be before"),
        ({"start": "2025-01-01", "end": "2026-02-01"}, "must not exceed"),
    ],
)
def test_candidate_time_range_is_bounded(payload, message):
    with pytest.raises(ValidationError, match=message):
        CandidateTimeRange.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"dimension": "region", "operator": "in", "value": "华东"},
        {"dimension": "region", "operator": "eq", "value": ["华东"]},
    ],
)
def test_candidate_filter_operator_matches_value_shape(payload):
    with pytest.raises(ValidationError, match="requires"):
        CandidateFilter.model_validate(payload)


def test_provider_output_enforces_disjoint_clarification_and_intent_shapes():
    clarification = {
        "status": "needs_clarification",
        "code": "metric_missing",
        "kind": None,
        "metric_ids": [],
        "dimensions": [],
        "current": None,
        "baseline": None,
        "filters": [],
        "change_direction": None,
        "sort_direction": None,
    }
    assert isinstance(
        IntentProviderOutput.model_validate(clarification).to_candidate(),
        ClarificationCandidate,
    )
    clarification["metric_ids"] = ["gmv"]
    with pytest.raises(ValueError, match="must not contain"):
        IntentProviderOutput.model_validate(clarification).to_candidate()

    incomplete = _candidate()
    incomplete["kind"] = None
    with pytest.raises(ValueError, match="incomplete"):
        IntentProviderOutput.model_validate(incomplete).to_candidate()


def test_provider_output_applies_safe_query_defaults():
    payload = _candidate()
    payload["change_direction"] = None
    payload["sort_direction"] = None

    candidate = IntentProviderOutput.model_validate(payload).to_candidate()

    assert candidate.change_direction == "absolute"
    assert candidate.sort_direction == "desc"


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"kind": "compare"}, "requires a baseline"),
        (
            {
                "kind": "compare",
                "metric_ids": ["gmv", "revenue"],
                "baseline": {"start": "2026-07-01", "end": "2026-07-31"},
            },
            "require one metric",
        ),
        (
            {"baseline": {"start": "2026-07-01", "end": "2026-07-31"}},
            "must not contain a baseline",
        ),
    ],
)
def test_resolved_candidate_shape_matches_intent_kind(updates, message):
    payload = _candidate()
    payload.update(updates)
    with pytest.raises(ValidationError, match=message):
        IntentProviderOutput.model_validate(payload).to_candidate()


def test_openai_provider_sends_only_strict_typed_intent_contract():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(_candidate())

    result = _provider(handler).generate("2026年8月GMV是多少", date(2026, 8, 31), None)

    assert isinstance(result.candidate, ResolvedIntentCandidate)
    assert result.attempts == 1
    assert result.usage.input_tokens == 120
    assert result.usage.cached_input_tokens == 20
    assert result.usage.output_tokens == 30
    assert result.usage.total_tokens == 150
    assert captured["store"] is False
    assert "tools" not in captured
    assert captured["text"]["format"]["type"] == "json_schema"
    assert captured["text"]["format"]["strict"] is True
    schema = captured["text"]["format"]["schema"]
    assert schema["type"] == "object"
    assert set(schema["required"]) == set(schema["properties"])
    assert "oneOf" not in schema
    assert schema["properties"]["code"]["type"] == ["string", "null"]
    assert schema["properties"]["current"]["$ref"] == "#/$defs/IntentTimeRangePayload"
    assert schema["$defs"]["IntentFilterPayload"]["properties"]["value"]["type"] == "array"
    assert schema["$defs"]["IntentFilterPayload"]["properties"]["value"]["items"]["type"] == [
        "string",
        "integer",
        "number",
    ]
    serialized = json.dumps(captured, ensure_ascii=False).casefold()
    assert "relation" not in serialized
    assert '"sql"' not in serialized


@pytest.mark.parametrize("transient_status", [429, 503])
def test_provider_retries_transient_failures_with_a_bounded_attempt_count(transient_status):
    calls = []
    pauses = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(transient_status) if len(calls) < 3 else _response(_candidate())

    result = _provider(handler, sleeper=pauses.append).generate("GMV", None, None)

    assert result.attempts == 3
    assert len(calls) == 3
    assert pauses == [0.1, 0.2]


def test_provider_does_not_retry_rejected_requests():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401)

    with pytest.raises(IntentProviderError, match="provider_request_rejected") as error:
        _provider(handler).generate("GMV", None, None)

    assert error.value.attempts == 1
    assert len(calls) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"output": []},
        {"output": [{"content": [{"type": "refusal", "refusal": "no"}]}]},
        {"output": [{"content": [{"type": "output_text", "text": "{}"}]}]},
    ],
)
def test_provider_retries_invalid_structured_outputs(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with pytest.raises(IntentProviderError, match="provider_invalid_output") as error:
        _provider(handler, max_attempts=2).generate("GMV", None, None)

    assert error.value.attempts == 2


@pytest.mark.parametrize(
    ("timeout", "attempts", "message"),
    [(0.0, 1, "timeout_seconds"), (31.0, 1, "timeout_seconds"), (1.0, 0, "max_attempts")],
)
def test_provider_configuration_is_bounded(timeout, attempts, message):
    catalog = SemanticCatalog.load()
    with pytest.raises(ValueError, match=message):
        OpenAIResponsesIntentProvider(
            api_key="key",
            model_id="model",
            model_version="1",
            catalog=catalog,
            prompt="typed only",
            timeout_seconds=timeout,
            max_attempts=attempts,
        )


def test_provider_timeout_exhaustion_falls_back_to_rules():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow provider", request=request)

    catalog = SemanticCatalog.load()
    parser = NaturalLanguageIntentParser(catalog)
    resolver = HybridIntentResolver(
        parser,
        _provider(handler, max_attempts=2),
        requested_provider_id="openai-responses",
    )

    result = resolver.resolve(AgentRequest(question="2026年8月GMV是多少"))

    assert result.value.metric_ids == ["gmv"]
    assert result.resolution.selected_provider_id == "rules"
    assert result.resolution.attempts == 2
    assert result.resolution.fallback is True
    assert result.resolution.fallback_reason == "provider_timeout_or_network"


class InvalidMetricProvider:
    provider_id = "fake-llm"
    model_id = "fake-model"
    model_version = "1"

    def generate(self, question, as_of, context):
        candidate = IntentProviderOutput.model_validate(_candidate("invented_metric")).to_candidate()
        return IntentProviderResult(candidate=candidate, attempts=1, duration_ms=1.0)


def test_catalog_rejects_llm_invented_identifier_before_rule_fallback():
    catalog = SemanticCatalog.load()
    resolver = HybridIntentResolver(
        NaturalLanguageIntentParser(catalog),
        InvalidMetricProvider(),
        requested_provider_id="fake-llm",
    )

    result = resolver.resolve(AgentRequest(question="2026年8月GMV是多少"))

    assert result.value.metric_ids == ["gmv"]
    assert result.resolution.fallback_reason == "candidate_semantic_rejected"


class StaticProvider:
    provider_id = "fake-llm"
    model_id = "fake-model"
    model_version = "1"

    def __init__(self, candidate):
        self.candidate = candidate

    def generate(self, question, as_of, context):
        return IntentProviderResult(candidate=self.candidate, attempts=1, duration_ms=1.0)


class RecordingProvider(StaticProvider):
    def __init__(self, candidate):
        super().__init__(candidate)
        self.questions = []

    def generate(self, question, as_of, context):
        self.questions.append(question)
        return super().generate(question, as_of, context)


def test_valid_candidate_and_clarification_use_llm_path():
    catalog = SemanticCatalog.load()
    parser = NaturalLanguageIntentParser(catalog)
    valid = IntentProviderOutput.model_validate(_candidate()).to_candidate()
    resolved = HybridIntentResolver(parser, StaticProvider(valid), requested_provider_id="fake")
    result = resolved.resolve(AgentRequest(question="anything"))
    assert result.resolution.selected_provider_id == "llm"
    assert result.resolution.fallback is False

    clarification = ClarificationCandidate(status="needs_clarification", code="time_missing")
    clarified = HybridIntentResolver(
        parser, StaticProvider(clarification), requested_provider_id="fake"
    ).resolve(AgentRequest(question="anything"))
    assert clarified.value.code == "time_missing"
    assert clarified.value.options


def test_sensitive_values_are_masked_before_llm_provider_invocation():
    catalog = SemanticCatalog.load()
    provider = RecordingProvider(IntentProviderOutput.model_validate(_candidate()).to_candidate())
    resolver = HybridIntentResolver(
        NaturalLanguageIntentParser(catalog), provider, requested_provider_id="fake"
    )

    resolver.resolve(AgentRequest(question="2026年8月GMV，联系 owner@example.com，手机13800138000"))

    assert provider.questions == ["2026年8月GMV，联系 [REDACTED_EMAIL]，手机[REDACTED_PHONE]"]


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(kind="compare", baseline={"start": "2026-08-15", "end": "2026-09-15"}),
        lambda value: value.update(
            filters=[
                {"dimension": "region", "operator": "eq", "value": "华东"},
                {"dimension": "region", "operator": "neq", "value": "华北"},
            ]
        ),
        lambda value: value.update(dimensions=["device"]),
    ],
)
def test_semantically_unsafe_candidate_is_rejected(mutation):
    catalog = SemanticCatalog.load()
    payload = _candidate("gross_profit")
    mutation(payload)
    candidate = IntentProviderOutput.model_validate(payload).to_candidate()
    resolver = HybridIntentResolver(
        NaturalLanguageIntentParser(catalog),
        StaticProvider(candidate),
        requested_provider_id="fake",
    )

    result = resolver.resolve(AgentRequest(question="2026年8月毛利是多少"))

    assert result.resolution.selected_provider_id == "rules"
    assert result.resolution.fallback_reason == "candidate_semantic_rejected"


def test_openai_configuration_without_credentials_degrades_to_rules(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    catalog = SemanticCatalog.load()
    resolver = build_intent_resolver(catalog, provider_name="openai")

    result = resolver.resolve(AgentRequest(question="2026年8月GMV是多少"))

    assert result.resolution.requested_provider_id == "openai-responses"
    assert result.resolution.fallback_reason == "provider_credentials_missing"
    assert result.resolution.selected_provider_id == "rules"


class UnusedAdapter:
    provider_id = "compatible-vendor"

    def create_response(self, payload, timeout_seconds):
        raise AssertionError("egress-disabled adapter must not be called")

    def health(self, model_id, timeout_seconds) -> AdapterHealth:
        raise AssertionError("governance must answer disabled health locally")


def test_explicit_egress_switch_blocks_and_audits_before_provider_call():
    catalog = SemanticCatalog.load()
    audit = InMemoryProviderAuditSink()
    policy = ProviderGovernancePolicy(
        version=1,
        egress_enabled=False,
        max_output_tokens=600,
        requests_per_minute=60,
        burst=1,
        circuit_failure_threshold=2,
        circuit_recovery_seconds=30,
        budget_window_seconds=3600,
        budget_max_requests=10,
        budget_max_cost_usd=Decimal("1"),
        budget_reservation_cost_usd=Decimal("0.01"),
        cost_alert_ratio=Decimal("0.8"),
        health_ttl_seconds=30,
        audit_path=None,
    )
    resolver = build_intent_resolver(
        catalog,
        provider_name="openai",
        api_key="resolved-secret",
        provider_adapter=UnusedAdapter(),
        governance_policy=policy,
        audit_sink=audit,
    )

    result = resolver.resolve(AgentRequest(question="2026年8月GMV是多少"))

    assert result.resolution.selected_provider_id == "rules"
    assert result.resolution.fallback_reason == "provider_egress_disabled"
    assert [event.reason for event in audit.events] == ["provider_egress_disabled"]


def test_provider_name_is_allowlisted():
    with pytest.raises(ValueError, match="must be rules or openai"):
        build_intent_resolver(SemanticCatalog.load(), provider_name="arbitrary")
