from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .intent_resolver import HybridIntentResolver, ResolvedIntent
from .models import AgentRequest, AnalysisIntent
from .provider_matrix import ProviderRegressionProfile


class CanaryIntentResolver:
    """Session-sticky resolver used for controlled candidate rollouts."""

    def __init__(
        self,
        primary: HybridIntentResolver,
        candidate: HybridIntentResolver,
        percentage: int,
        *,
        salt: str,
    ):
        if not 0 <= percentage <= 100:
            raise ValueError("canary percentage must be between 0 and 100")
        if not salt.strip():
            raise ValueError("canary salt must not be empty")
        self.primary = primary
        self.candidate = candidate
        self.percentage = percentage
        self.salt = salt
        self.parser = primary.parser
        self.requested_provider_id = candidate.requested_provider_id
        self.provider = candidate.provider
        self.unavailable_reason = candidate.unavailable_reason

    def resolve(
        self,
        request: AgentRequest,
        context: AnalysisIntent | None = None,
    ) -> ResolvedIntent:
        return self._selected(request).resolve(request, context)

    def rollout_snapshot(self) -> dict[str, object]:
        return {
            "strategy": "stable_hash",
            "percentage": self.percentage,
            "primary_provider_id": self.primary.requested_provider_id,
            "candidate_provider_id": self.candidate.requested_provider_id,
            "candidate_configured": self.candidate.provider is not None,
        }

    def _selected(self, request: AgentRequest) -> HybridIntentResolver:
        identity = str(request.session_id) if request.session_id else request.question.casefold().strip()
        digest = hashlib.sha256(f"{self.salt}:{identity}".encode()).digest()
        bucket = int.from_bytes(digest[:8], "big") % 100
        return self.candidate if bucket < self.percentage else self.primary


def validate_canary_approval(path: Path, profile: ProviderRegressionProfile) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    regression = payload.get("regression", {})
    candidate = payload.get("candidate", {})
    versions = candidate.get("versions", {}) if isinstance(candidate, dict) else {}
    if (
        payload.get("candidate_profile") != profile.profile_id
        or not isinstance(regression, dict)
        or regression.get("verdict") != "promote"
        or versions.get("model_id") != profile.model_id
        or versions.get("model_version") != profile.model_version
        or versions.get("prompt_hash") != profile.prompt_sha256
    ):
        raise ValueError("canary approval does not match a promoted candidate evaluation")
