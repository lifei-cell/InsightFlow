from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import fmean
from typing import Any

from .models import IntentResolution
from .pricing import ModelPricing


@dataclass
class LLMEvaluationTelemetry:
    durations_ms: list[float] = field(default_factory=list)
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    fallback_count: int = 0

    def observe(self, resolution: IntentResolution) -> None:
        if resolution.selected_provider_id == "llm":
            self.durations_ms.append(resolution.duration_ms)
            self.input_tokens += resolution.input_tokens
            self.cached_input_tokens += resolution.cached_input_tokens
            self.output_tokens += resolution.output_tokens
            self.total_tokens += resolution.total_tokens
        if resolution.fallback:
            self.fallback_count += 1

    def report(self, total_requests: int, pricing: ModelPricing | None) -> dict[str, Any]:
        durations = sorted(self.durations_ms)
        latency = {
            "mean": round(fmean(durations), 3) if durations else None,
            "p95": round(durations[math.ceil(len(durations) * 0.95) - 1], 3) if durations else None,
            "max": round(durations[-1], 3) if durations else None,
        }
        estimated_cost = None
        pricing_payload = None
        if pricing is not None:
            estimated_cost = pricing.estimate(
                input_tokens=self.input_tokens,
                cached_input_tokens=self.cached_input_tokens,
                output_tokens=self.output_tokens,
            )
            pricing_payload = {
                "model_id": pricing.model_id,
                "version": pricing.version,
                "currency": pricing.currency,
                "as_of": pricing.as_of,
                "source": pricing.source,
                "pricing_tier": pricing.pricing_tier,
                "input_per_million": float(pricing.input_per_million),
                "cached_input_per_million": float(pricing.cached_input_per_million),
                "output_per_million": float(pricing.output_per_million),
            }
        return {
            "selected_calls": len(durations),
            "fallback_count": self.fallback_count,
            "fallback_rate": round(self.fallback_count / total_requests, 6) if total_requests else 0.0,
            "latency_ms": latency,
            "tokens": {
                "input": self.input_tokens,
                "cached_input": self.cached_input_tokens,
                "output": self.output_tokens,
                "total": self.total_tokens,
            },
            "estimated_cost": {
                "amount": round(float(estimated_cost), 6) if estimated_cost is not None else None,
                "currency": pricing.currency if pricing is not None else None,
                "pricing": pricing_payload,
            },
        }
