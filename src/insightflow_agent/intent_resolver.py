from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from insightflow_data.config import ROOT
from insightflow_query.catalog import SemanticCatalog
from insightflow_query.errors import SemanticQueryError
from insightflow_query.models import SemanticFilter, TimeRange

from .intent_contract import (
    CandidateTimeRange,
    ClarificationCandidate,
    ResolvedIntentCandidate,
)
from .intent_provider import (
    IntentProviderError,
    OpenAIResponsesIntentProvider,
    StructuredIntentProvider,
)
from .models import (
    AgentRequest,
    AnalysisIntent,
    Clarification,
    ClarificationCode,
    IntentResolution,
)
from .parser import NaturalLanguageIntentParser
from .pricing import load_model_pricing
from .privacy import mask_text
from .provider_adapter import (
    HttpOpenAICompatibleProviderAdapter,
    OpenAICompatibleProviderAdapter,
)
from .provider_audit import ProviderAuditSink
from .provider_governance import (
    GovernedOpenAICompatibleAdapter,
    ProviderGovernancePolicy,
    load_governance_policy,
)
from .secrets import SecretManager, SecretResolutionError, resolve_api_key

RULE_MODEL_ID = "deterministic-rules-engine"
RULE_MODEL_VERSION = "1.1.0"
DEFAULT_PROMPT_PATH = ROOT / "prompts" / "intent-provider-v1.md"


@dataclass(frozen=True)
class ResolvedIntent:
    value: AnalysisIntent | Clarification
    resolution: IntentResolution


class IntentResolver(Protocol):
    parser: NaturalLanguageIntentParser
    requested_provider_id: str
    provider: StructuredIntentProvider | None
    unavailable_reason: str | None

    def resolve(
        self,
        request: AgentRequest,
        context: AnalysisIntent | None = None,
    ) -> ResolvedIntent: ...


class IntentCandidateError(ValueError):
    pass


class HybridIntentResolver:
    def __init__(
        self,
        parser: NaturalLanguageIntentParser,
        provider: StructuredIntentProvider | None = None,
        *,
        requested_provider_id: str = "rules",
        unavailable_reason: str | None = None,
    ):
        self.parser = parser
        self.catalog = parser.catalog
        self.provider = provider
        self.requested_provider_id = requested_provider_id
        self.unavailable_reason = unavailable_reason

    def resolve(
        self,
        request: AgentRequest,
        context: AnalysisIntent | None = None,
    ) -> ResolvedIntent:
        started = time.perf_counter()
        request = request.model_copy(update={"question": mask_text(request.question)})
        if self.provider is None:
            return self._rules(
                request,
                context,
                started,
                fallback=self.requested_provider_id != "rules",
                reason=self.unavailable_reason,
            )
        try:
            provider_result = self.provider.generate(request.question, request.as_of, context)
            value = self._validate_candidate(provider_result.candidate)
            return ResolvedIntent(
                value=value,
                resolution=IntentResolution(
                    requested_provider_id=self.requested_provider_id,
                    selected_provider_id="llm",
                    model_id=self.provider.model_id,
                    model_version=self.provider.model_version,
                    attempts=provider_result.attempts,
                    duration_ms=provider_result.duration_ms,
                    input_tokens=provider_result.usage.input_tokens,
                    cached_input_tokens=provider_result.usage.cached_input_tokens,
                    output_tokens=provider_result.usage.output_tokens,
                    total_tokens=provider_result.usage.total_tokens,
                    provider_request_id=provider_result.request_id,
                    client_request_id=provider_result.client_request_id,
                    rate_limits=provider_result.rate_limits,
                ),
            )
        except IntentProviderError as exc:
            return self._rules(request, context, started, True, exc.code, exc.attempts)
        except (IntentCandidateError, SemanticQueryError, ValidationError, ValueError):
            return self._rules(request, context, started, True, "candidate_semantic_rejected", 1)

    def _rules(
        self,
        request: AgentRequest,
        context: AnalysisIntent | None,
        started: float,
        fallback: bool,
        reason: str | None,
        attempts: int = 0,
    ) -> ResolvedIntent:
        return ResolvedIntent(
            value=self.parser.parse(request, context),
            resolution=IntentResolution(
                requested_provider_id=self.requested_provider_id,
                selected_provider_id="rules",
                model_id=RULE_MODEL_ID,
                model_version=RULE_MODEL_VERSION,
                attempts=attempts,
                duration_ms=(time.perf_counter() - started) * 1000,
                fallback=fallback,
                fallback_reason=reason,
            ),
        )

    def _validate_candidate(
        self,
        candidate: ResolvedIntentCandidate | ClarificationCandidate,
    ) -> AnalysisIntent | Clarification:
        if isinstance(candidate, ClarificationCandidate):
            return self._clarification(candidate.code)
        metric_ids = candidate.metric_ids
        metrics = [self.catalog.metric(metric_id) for metric_id in metric_ids]
        self.catalog.dataset_for(metric_ids)
        filter_dimensions = [item.dimension for item in candidate.filters]
        self.catalog.validate_dimensions(metrics, candidate.dimensions)
        self.catalog.validate_dimensions(metrics, filter_dimensions)
        if len(filter_dimensions) != len(set(filter_dimensions)):
            raise IntentCandidateError("duplicate dimensions are not allowed")
        if candidate.baseline and self._overlaps(candidate.current, candidate.baseline):
            raise IntentCandidateError("current and baseline periods must not overlap")
        return AnalysisIntent(
            kind=candidate.kind,
            metric_ids=metric_ids,
            dimensions=candidate.dimensions,
            current=TimeRange(
                start=candidate.current.start,
                end=candidate.current.end,
            ),
            baseline=(
                TimeRange(start=candidate.baseline.start, end=candidate.baseline.end)
                if candidate.baseline
                else None
            ),
            filters=[
                SemanticFilter(
                    dimension=item.dimension,
                    operator=item.operator,
                    value=item.value,
                )
                for item in candidate.filters
            ],
            change_direction=candidate.change_direction,
            sort_direction=candidate.sort_direction,
        )

    def _clarification(self, code: ClarificationCode) -> Clarification:
        templates: dict[str, tuple[str, list[str]]] = {
            "metric_missing": (
                "请明确要分析的指标，例如 GMV、毛利、毛利率、退款率、CAC 或 CVR。",
                list(self.catalog.metrics),
            ),
            "metric_ambiguous": (
                "周期对比和根因分析每次只支持一个主指标，请选择一个指标。",
                list(self.catalog.metrics),
            ),
            "time_missing": (
                "请提供分析时间，例如 2026年8月或明确的起止日期。",
                ["2026年8月", "2026-08-01 到 2026-08-31"],
            ),
            "time_ambiguous": (
                "时间表达存在歧义，请提供完整年月或明确的起止日期。",
                ["2026年8月", "设置 as_of"],
            ),
            "unsupported_dimension": (
                "所选指标不支持请求的分析维度，请改用目录允许的维度。",
                sorted(self.catalog.dimension_metadata),
            ),
        }
        message, options = templates[code]
        return Clarification(code=code, message=message, options=options)

    @staticmethod
    def _overlaps(current: CandidateTimeRange, baseline: CandidateTimeRange) -> bool:
        return current.start <= baseline.end and baseline.start <= current.end


def build_intent_resolver(
    catalog: SemanticCatalog,
    parser: NaturalLanguageIntentParser | None = None,
    *,
    provider_name: str | None = None,
    api_key: str | None = None,
    model_id: str | None = None,
    model_version: str | None = None,
    vendor_id: str | None = None,
    prompt_path: Path = DEFAULT_PROMPT_PATH,
    secret_manager: SecretManager | None = None,
    provider_adapter: OpenAICompatibleProviderAdapter | None = None,
    governance_policy: ProviderGovernancePolicy | None = None,
    audit_sink: ProviderAuditSink | None = None,
) -> HybridIntentResolver:
    rules = parser or NaturalLanguageIntentParser(catalog)
    selected = (
        (provider_name if provider_name is not None else os.getenv("INSIGHTFLOW_LLM_PROVIDER") or "rules")
        .strip()
        .casefold()
    )
    if selected == "rules":
        return HybridIntentResolver(rules)
    if selected != "openai":
        raise ValueError("INSIGHTFLOW_LLM_PROVIDER must be rules or openai")
    resolved_model = model_id or os.getenv("INSIGHTFLOW_LLM_MODEL") or "gpt-5-mini"
    resolved_version = model_version or os.getenv("INSIGHTFLOW_LLM_MODEL_VERSION") or resolved_model
    try:
        resolved_key = api_key if api_key is not None else resolve_api_key(secret_manager)
    except SecretResolutionError:
        resolved_key = None
    if not resolved_key:
        return HybridIntentResolver(
            rules,
            requested_provider_id="openai-responses",
            unavailable_reason="provider_credentials_missing",
        )
    policy = governance_policy or load_governance_policy()
    prompt = prompt_path.read_text(encoding="utf-8")
    resolved_vendor_id = vendor_id or os.getenv("INSIGHTFLOW_LLM_VENDOR_ID") or "openai-compatible"
    adapter = provider_adapter or HttpOpenAICompatibleProviderAdapter(
        api_key=resolved_key,
        base_url=os.getenv("INSIGHTFLOW_LLM_BASE_URL", "https://api.openai.com"),
        provider_id=resolved_vendor_id,
    )
    governed_adapter = GovernedOpenAICompatibleAdapter(
        adapter,
        model_id=resolved_model,
        model_version=resolved_version,
        pricing=load_model_pricing(resolved_model),
        policy=policy,
        audit_sink=audit_sink,
        prompt_hash=_sha256_text(prompt),
        catalog_hash=catalog.hash,
    )
    provider = OpenAIResponsesIntentProvider(
        model_id=resolved_model,
        model_version=resolved_version,
        catalog=catalog,
        prompt=prompt,
        timeout_seconds=float(os.getenv("INSIGHTFLOW_LLM_TIMEOUT_SECONDS", "2")),
        max_attempts=int(os.getenv("INSIGHTFLOW_LLM_MAX_ATTEMPTS", "3")),
        adapter=governed_adapter,
    )
    return HybridIntentResolver(
        rules,
        provider,
        requested_provider_id=provider.provider_id,
    )


def build_runtime_intent_resolver(
    catalog: SemanticCatalog,
    parser: NaturalLanguageIntentParser | None = None,
) -> IntentResolver:
    """Build the normal resolver and optionally wrap it in a canary rollout."""
    primary = build_intent_resolver(catalog, parser)
    profile_id = os.getenv("INSIGHTFLOW_LLM_CANARY_PROFILE", "").strip()
    if not profile_id:
        return primary
    from .provider_matrix import select_provider_profile
    from .rollout import CanaryIntentResolver, validate_canary_approval

    profile = select_provider_profile(profile_id)
    approval_path = os.getenv("INSIGHTFLOW_LLM_CANARY_APPROVAL", "").strip()
    if not approval_path:
        raise ValueError("INSIGHTFLOW_LLM_CANARY_APPROVAL is required for canary rollout")
    validate_canary_approval(Path(approval_path), profile)
    candidate = build_intent_resolver(
        catalog,
        parser or primary.parser,
        provider_name=profile.provider,
        model_id=profile.model_id,
        model_version=profile.model_version,
        vendor_id=profile.vendor_id,
        prompt_path=profile.prompt_path,
    )
    return CanaryIntentResolver(
        primary,
        candidate,
        int(os.getenv("INSIGHTFLOW_LLM_CANARY_PERCENT", "0")),
        salt=os.getenv("INSIGHTFLOW_LLM_CANARY_SALT", "insightflow-canary-v1"),
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
