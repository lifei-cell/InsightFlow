from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol


class SecretResolutionError(ValueError):
    """Raised when a configured secret reference cannot be resolved safely."""


class SecretManager(Protocol):
    def resolve(self, reference: str) -> str | None: ...


class EnvironmentSecretManager:
    scheme = "env"

    def resolve(self, reference: str) -> str | None:
        scheme, separator, name = reference.partition(":")
        if separator != ":" or scheme != self.scheme or not name:
            raise SecretResolutionError("invalid environment secret reference")
        value = os.getenv(name)
        return value.strip() if value and value.strip() else None


class MountedFileSecretManager:
    scheme = "file"

    def resolve(self, reference: str) -> str | None:
        scheme, separator, raw_path = reference.partition(":")
        if separator != ":" or scheme != self.scheme or not raw_path:
            raise SecretResolutionError("invalid mounted-file secret reference")
        path = Path(raw_path).expanduser()
        if not path.is_file():
            return None
        if path.stat().st_size > 4096:
            raise SecretResolutionError("secret file exceeds 4096 bytes")
        value = path.read_text(encoding="utf-8").strip()
        return value or None


class CompositeSecretManager:
    def __init__(self, managers: tuple[SecretManager, ...] | None = None):
        self._managers = managers or (
            EnvironmentSecretManager(),
            MountedFileSecretManager(),
        )

    def resolve(self, reference: str) -> str | None:
        scheme, separator, _ = reference.partition(":")
        if separator != ":":
            raise SecretResolutionError("secret reference must use scheme:value")
        for manager in self._managers:
            if getattr(manager, "scheme", None) == scheme:
                return manager.resolve(reference)
        raise SecretResolutionError(f"unsupported secret reference scheme: {scheme}")


def resolve_api_key(
    manager: SecretManager | None = None,
    reference: str | None = None,
) -> str | None:
    selected_reference = reference or os.getenv(
        "INSIGHTFLOW_LLM_API_KEY_SECRET_REF",
        "env:OPENAI_API_KEY",
    )
    if selected_reference is None:
        return None
    return (manager or CompositeSecretManager()).resolve(selected_reference)
