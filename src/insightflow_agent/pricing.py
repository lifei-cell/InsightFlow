from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

from insightflow_data.config import ROOT

DEFAULT_PRICING_CONFIG = ROOT / "config" / "llm_pricing.yaml"
ONE_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class ModelPricing:
    model_id: str
    version: int
    currency: str
    as_of: str
    source: str
    pricing_tier: str | None
    input_per_million: Decimal
    cached_input_per_million: Decimal
    output_per_million: Decimal

    def estimate(
        self,
        *,
        input_tokens: int,
        cached_input_tokens: int,
        output_tokens: int,
    ) -> Decimal:
        uncached_input_tokens = max(input_tokens - cached_input_tokens, 0)
        return (
            Decimal(uncached_input_tokens) * self.input_per_million
            + Decimal(cached_input_tokens) * self.cached_input_per_million
            + Decimal(output_tokens) * self.output_per_million
        ) / ONE_MILLION


def load_model_pricing(
    model_id: str,
    path: Path = DEFAULT_PRICING_CONFIG,
) -> ModelPricing | None:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    model = payload.get("models", {}).get(model_id)
    if not isinstance(model, dict):
        return None
    return ModelPricing(
        model_id=model_id,
        version=int(payload["version"]),
        currency=str(payload["currency"]),
        as_of=str(model.get("as_of", payload["as_of"])),
        source=str(model.get("source", payload["source"])),
        pricing_tier=str(model["pricing_tier"]) if "pricing_tier" in model else None,
        input_per_million=Decimal(str(model["input_per_million"])),
        cached_input_per_million=Decimal(str(model["cached_input_per_million"])),
        output_per_million=Decimal(str(model["output_per_million"])),
    )
