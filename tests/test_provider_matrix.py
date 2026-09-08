from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from insightflow_agent.provider_matrix import (
    ProviderMatrixError,
    load_provider_matrix,
    main,
    matrix_report,
)


def test_default_provider_matrix_binds_model_prompt_and_pricing_versions():
    profiles = load_provider_matrix()
    report = matrix_report()

    assert {profile.profile_id for profile in profiles} == {
        "openai-gpt-5-mini-2025-08-07",
        "deepseek-v4-flash-0731",
    }
    assert report["matrix_version"] == 1
    assert all(profile["prompt_sha256"] for profile in report["profiles"])
    assert all(profile["pricing_version"] == 1 for profile in report["profiles"])


def test_provider_matrix_rejects_stale_prompt_hash(artifact_dir: Path):
    matrix = {
        "version": 1,
        "profiles": [
            {
                "id": "stale-profile",
                "provider": "openai",
                "vendor_id": "openai",
                "model_id": "gpt-5-mini-2025-08-07",
                "model_version": "2025-08-07",
                "prompt": {
                    "id": "typed-intent-adapter",
                    "version": "1.0.0",
                    "path": "prompts/intent-provider-v1.md",
                    "sha256": "0" * 64,
                },
                "pricing": {
                    "model_id": "gpt-5-mini-2025-08-07",
                    "version": 1,
                    "as_of": "2026-09-08",
                },
            }
        ],
    }
    path = artifact_dir / "matrix.yaml"
    path.write_text(yaml.safe_dump(matrix), encoding="utf-8")

    with pytest.raises(ProviderMatrixError, match="prompt hash mismatch"):
        load_provider_matrix(path)


def test_provider_matrix_cli_returns_success(capsys):
    assert main(["--profile", "deepseek-v4-flash-0731"]) == 0
    assert '"profile_id": "deepseek-v4-flash-0731"' in capsys.readouterr().out
