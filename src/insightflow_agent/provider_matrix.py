from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from insightflow_data.config import ROOT

from .pricing import ModelPricing, load_model_pricing

DEFAULT_PROVIDER_MATRIX = ROOT / "config" / "provider_regression_matrix.yaml"


class ProviderMatrixError(ValueError):
    """Raised when the version regression matrix is incomplete or stale."""


@dataclass(frozen=True)
class ProviderRegressionProfile:
    profile_id: str
    matrix_version: int
    provider: Literal["openai"]
    vendor_id: str
    model_id: str
    model_version: str
    prompt_id: str
    prompt_version: str
    prompt_path: Path
    prompt_sha256: str
    pricing_model_id: str
    pricing_version: int
    pricing_as_of: str

    def report(self, pricing: ModelPricing) -> dict[str, Any]:
        payload = asdict(self)
        payload["prompt_path"] = str(self.prompt_path.relative_to(ROOT)).replace("\\", "/")
        payload["pricing_source"] = pricing.source
        payload["pricing_tier"] = pricing.pricing_tier
        return payload


def load_provider_matrix(
    path: Path = DEFAULT_PROVIDER_MATRIX,
) -> tuple[ProviderRegressionProfile, ...]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    matrix_version = int(payload.get("version", 0))
    if matrix_version < 1 or not isinstance(payload.get("profiles"), list):
        raise ProviderMatrixError("provider matrix must have a positive version and profiles")
    if not payload["profiles"]:
        raise ProviderMatrixError("provider matrix must contain at least one profile")
    profiles: list[ProviderRegressionProfile] = []
    seen: set[str] = set()
    for raw in payload["profiles"]:
        profile_id = str(raw["id"])
        if profile_id in seen:
            raise ProviderMatrixError(f"duplicate provider matrix profile: {profile_id}")
        seen.add(profile_id)
        if raw["provider"] != "openai":
            raise ProviderMatrixError(f"unsupported provider in matrix profile: {profile_id}")
        prompt = raw["prompt"]
        pricing_ref = raw["pricing"]
        prompt_path = (ROOT / str(prompt["path"])).resolve()
        if not prompt_path.is_relative_to(ROOT.resolve()):
            raise ProviderMatrixError(f"prompt path escapes repository root: {profile_id}")
        if not prompt_path.is_file():
            raise ProviderMatrixError(f"prompt file is missing for profile: {profile_id}")
        prompt_hash = hashlib.sha256(prompt_path.read_bytes()).hexdigest()
        if prompt_hash != str(prompt["sha256"]).casefold():
            raise ProviderMatrixError(f"prompt hash mismatch for profile: {profile_id}")
        pricing = load_model_pricing(str(pricing_ref["model_id"]))
        if pricing is None:
            raise ProviderMatrixError(f"pricing entry is missing for profile: {profile_id}")
        if pricing.version != int(pricing_ref["version"]):
            raise ProviderMatrixError(f"pricing version mismatch for profile: {profile_id}")
        if pricing.as_of != str(pricing_ref["as_of"]):
            raise ProviderMatrixError(f"pricing date mismatch for profile: {profile_id}")
        profiles.append(
            ProviderRegressionProfile(
                profile_id=profile_id,
                matrix_version=matrix_version,
                provider="openai",
                vendor_id=str(raw["vendor_id"]),
                model_id=str(raw["model_id"]),
                model_version=str(raw["model_version"]),
                prompt_id=str(prompt["id"]),
                prompt_version=str(prompt["version"]),
                prompt_path=prompt_path,
                prompt_sha256=prompt_hash,
                pricing_model_id=str(pricing_ref["model_id"]),
                pricing_version=int(pricing_ref["version"]),
                pricing_as_of=str(pricing_ref["as_of"]),
            )
        )
    return tuple(profiles)


def select_provider_profile(
    profile_id: str,
    path: Path = DEFAULT_PROVIDER_MATRIX,
) -> ProviderRegressionProfile:
    for profile in load_provider_matrix(path):
        if profile.profile_id == profile_id:
            return profile
    raise ProviderMatrixError(f"unknown provider matrix profile: {profile_id}")


def matrix_report(path: Path = DEFAULT_PROVIDER_MATRIX) -> dict[str, Any]:
    profiles = load_provider_matrix(path)
    return {
        "matrix_version": profiles[0].matrix_version if profiles else None,
        "profiles": [profile.report(_required_pricing(profile.pricing_model_id)) for profile in profiles],
    }


def _required_pricing(model_id: str) -> ModelPricing:
    pricing = load_model_pricing(model_id)
    if pricing is None:
        raise ProviderMatrixError(f"pricing entry is missing for model: {model_id}")
    return pricing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insightflow-provider-matrix")
    parser.add_argument("--matrix", type=Path, default=DEFAULT_PROVIDER_MATRIX)
    parser.add_argument("--profile")
    args = parser.parse_args(argv)
    try:
        if args.profile:
            profile = select_provider_profile(args.profile, args.matrix)
            report = profile.report(_required_pricing(profile.pricing_model_id))
        else:
            report = matrix_report(args.matrix)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"Provider matrix validation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2) + "\n", end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
