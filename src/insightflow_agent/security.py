from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


class AuthenticationError(RuntimeError):
    """Raised when bearer credentials are absent or invalid."""


class AuthenticationConfigurationError(RuntimeError):
    """Raised when no API credentials have been configured."""


class CursorError(ValueError):
    """Raised when a pagination cursor is invalid or belongs to another actor."""


@dataclass(frozen=True)
class AuthPrincipal:
    tenant_id: UUID
    user_id: UUID


INTERNAL_PRINCIPAL = AuthPrincipal(
    tenant_id=UUID("00000000-0000-0000-0000-000000000001"),
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
)


class BearerAuthenticator(Protocol):
    def authenticate(self, token: str | None) -> AuthPrincipal: ...


class StaticBearerAuthenticator:
    """Maps bearer-token digests to immutable tenant/user identities."""

    def __init__(self, credentials: dict[bytes, AuthPrincipal]):
        self._credentials = dict(credentials)

    @classmethod
    def from_plaintext(cls, credentials: dict[str, AuthPrincipal]) -> StaticBearerAuthenticator:
        if any(len(token) < 16 for token in credentials):
            raise ValueError("bearer tokens must contain at least 16 characters")
        return cls({_token_digest(token): principal for token, principal in credentials.items()})

    @classmethod
    def from_environment(cls) -> StaticBearerAuthenticator:
        raw = os.getenv("INSIGHTFLOW_AUTH_TOKENS")
        if not raw:
            return cls({})
        try:
            records = json.loads(raw)
            if not isinstance(records, list):
                raise ValueError("token configuration must be a JSON array")
            plaintext: dict[str, AuthPrincipal] = {}
            for item in records:
                if not isinstance(item, dict) or set(item) != {"token", "tenant_id", "user_id"}:
                    raise ValueError("each token entry must declare token, tenant_id and user_id")
                token = str(item["token"])
                if token in plaintext:
                    raise ValueError("bearer tokens must be unique")
                plaintext[token] = AuthPrincipal(
                    tenant_id=UUID(str(item["tenant_id"])),
                    user_id=UUID(str(item["user_id"])),
                )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise AuthenticationConfigurationError("invalid INSIGHTFLOW_AUTH_TOKENS") from exc
        return cls.from_plaintext(plaintext)

    def authenticate(self, token: str | None) -> AuthPrincipal:
        if not self._credentials:
            raise AuthenticationConfigurationError("API authentication is not configured")
        if token is None or not token:
            raise AuthenticationError("invalid bearer credentials")
        principal = self._credentials.get(_token_digest(token))
        if principal is None:
            raise AuthenticationError("invalid bearer credentials")
        return principal


@dataclass(frozen=True)
class CursorPosition:
    session_id: UUID
    tenant_id: UUID
    user_id: UUID
    before_turn: int


@dataclass(frozen=True)
class HistoryCursorPosition:
    tenant_id: UUID
    user_id: UUID
    before_created_at: datetime
    before_analysis_id: str


class CursorCodec:
    def __init__(self, secret: bytes):
        if len(secret) < 32:
            raise ValueError("cursor secret must contain at least 32 bytes")
        self._secret = secret

    @classmethod
    def from_environment(cls) -> CursorCodec:
        raw = os.getenv("INSIGHTFLOW_CURSOR_SECRET")
        return cls(raw.encode("utf-8") if raw else secrets.token_bytes(32))

    def encode(self, position: CursorPosition) -> str:
        import base64

        payload = json.dumps(
            {"b": position.before_turn},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        signature = hmac.digest(self._secret, self._bound_payload(payload, position), "sha256")
        return base64.urlsafe_b64encode(payload + signature).rstrip(b"=").decode("ascii")

    def decode(self, cursor: str, principal: AuthPrincipal, session_id: UUID) -> CursorPosition:
        import base64

        try:
            padding = "=" * (-len(cursor) % 4)
            packed = base64.b64decode(cursor + padding, altchars=b"-_", validate=True)
            payload, signature = packed[:-32], packed[-32:]
            expected_position = CursorPosition(
                session_id=session_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                before_turn=1,
            )
            expected = hmac.digest(
                self._secret,
                self._bound_payload(payload, expected_position),
                "sha256",
            )
            if len(payload) == 0 or not hmac.compare_digest(signature, expected):
                raise CursorError("invalid pagination cursor")
            data = json.loads(payload)
            position = CursorPosition(
                session_id=session_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                before_turn=int(data["b"]),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise CursorError("invalid pagination cursor") from exc
        if position.before_turn < 1:
            raise CursorError("invalid pagination cursor")
        return position

    def encode_history(self, position: HistoryCursorPosition) -> str:
        import base64

        payload = json.dumps(
            {
                "a": position.before_analysis_id,
                "t": position.before_created_at.isoformat(),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        signature = hmac.digest(
            self._secret,
            self._bound_history_payload(payload, position.tenant_id, position.user_id),
            "sha256",
        )
        return base64.urlsafe_b64encode(payload + signature).rstrip(b"=").decode("ascii")

    def decode_history(self, cursor: str, principal: AuthPrincipal) -> HistoryCursorPosition:
        import base64

        try:
            padding = "=" * (-len(cursor) % 4)
            packed = base64.b64decode(cursor + padding, altchars=b"-_", validate=True)
            payload, signature = packed[:-32], packed[-32:]
            expected = hmac.digest(
                self._secret,
                self._bound_history_payload(payload, principal.tenant_id, principal.user_id),
                "sha256",
            )
            if len(payload) == 0 or not hmac.compare_digest(signature, expected):
                raise CursorError("invalid pagination cursor")
            data = json.loads(payload)
            position = HistoryCursorPosition(
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                before_created_at=datetime.fromisoformat(str(data["t"])),
                before_analysis_id=str(UUID(str(data["a"]))),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise CursorError("invalid pagination cursor") from exc
        if position.before_created_at.tzinfo is None:
            raise CursorError("invalid pagination cursor")
        return position

    @staticmethod
    def _bound_payload(payload: bytes, position: CursorPosition) -> bytes:
        return (
            payload
            + position.session_id.bytes
            + position.tenant_id.bytes
            + position.user_id.bytes
        )

    @staticmethod
    def _bound_history_payload(payload: bytes, tenant_id: UUID, user_id: UUID) -> bytes:
        return payload + b"history" + tenant_id.bytes + user_id.bytes


def _token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()
