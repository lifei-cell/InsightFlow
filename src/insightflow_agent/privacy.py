from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .models import AgentResponse, FeedbackRequest

_SENSITIVE_KEYS = {
    "access_token",
    "api_key",
    "authorization",
    "bank_card",
    "client_secret",
    "email",
    "id_card",
    "mobile",
    "password",
    "phone",
    "refresh_token",
    "secret",
    "token",
}
_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]+=*"), "Bearer [REDACTED]"),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;]+"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)\bsk-[a-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?<![\w.])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}(?![\w.])"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[REDACTED_ID]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[REDACTED_CARD]"),
)


def mask_text(value: str) -> str:
    masked = value
    for pattern, replacement in _PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def sanitize_value(value: Any, key: str | None = None) -> Any:
    if key is not None and key.lower() in _SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, Mapping):
        return {str(item_key): sanitize_value(item, str(item_key)) for item_key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_value(item) for item in value)
    return value


def sanitize_agent_response(response: AgentResponse) -> AgentResponse:
    return AgentResponse.model_validate(sanitize_value(response.model_dump(mode="python")))


def sanitize_feedback(request: FeedbackRequest) -> FeedbackRequest:
    return FeedbackRequest(
        rating=request.rating,
        comment=mask_text(request.comment) if request.comment is not None else None,
        correction=sanitize_value(request.correction) if request.correction is not None else None,
    )
