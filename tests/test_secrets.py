from __future__ import annotations

from pathlib import Path

import pytest

from insightflow_agent.secrets import (
    CompositeSecretManager,
    EnvironmentSecretManager,
    MountedFileSecretManager,
    SecretResolutionError,
    resolve_api_key,
)


def test_environment_secret_reference_is_resolved_without_persisting_value(monkeypatch):
    monkeypatch.setenv("PROVIDER_TEST_KEY", "  private-value  ")

    assert resolve_api_key(EnvironmentSecretManager(), "env:PROVIDER_TEST_KEY") == "private-value"


def test_mounted_secret_file_is_bounded(artifact_dir: Path):
    secret = artifact_dir / "provider-key"
    secret.write_text("file-secret\n", encoding="utf-8")

    assert MountedFileSecretManager().resolve(f"file:{secret}") == "file-secret"

    secret.write_bytes(b"x" * 4097)
    with pytest.raises(SecretResolutionError, match="exceeds"):
        MountedFileSecretManager().resolve(f"file:{secret}")


def test_secret_manager_rejects_unknown_reference_scheme():
    with pytest.raises(SecretResolutionError, match="unsupported"):
        CompositeSecretManager().resolve("vault:provider/key")
