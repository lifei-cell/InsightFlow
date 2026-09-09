from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from .models import AgentResponse, AnalysisRunRecord, FeedbackRecord, FeedbackRequest
from .security import INTERNAL_PRINCIPAL, AuthPrincipal


class RunNotFoundError(LookupError):
    """Raised when an owned analysis run does not exist."""


class SessionAccessDeniedError(LookupError):
    """Raised when a session exists but belongs to another actor."""


class IdempotencyConflictError(ValueError):
    """Raised when an idempotency key is reused with a different payload."""


class InvalidIdempotencyKeyError(ValueError):
    """Raised when a feedback idempotency key violates the public contract."""


@dataclass(frozen=True)
class RetentionPolicy:
    days: int = 180

    def __post_init__(self) -> None:
        if not 1 <= self.days <= 3650:
            raise ValueError("retention days must be between 1 and 3650")

    def expires_at(self, created_at: datetime) -> datetime:
        return created_at + timedelta(days=self.days)


@dataclass(frozen=True)
class RunPageSlice:
    items: list[AnalysisRunRecord]
    has_more: bool


@dataclass(frozen=True)
class HistoryPageSlice:
    items: list[AnalysisRunRecord]
    has_more: bool


@dataclass(frozen=True)
class PurgeResult:
    sessions: int = 0
    runs: int = 0
    feedback: int = 0


class AgentRunStore(Protocol):
    def assert_session_access(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> None: ...

    def record(
        self,
        response: AgentResponse,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
        source_job_id: UUID | None = None,
    ) -> AnalysisRunRecord: ...

    def latest_completed(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None: ...

    def get_run(
        self, analysis_id: str, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None: ...

    def list_runs(
        self,
        session_id: UUID,
        limit: int = 20,
        before_turn: int | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> RunPageSlice: ...

    def list_history(
        self,
        limit: int = 20,
        before: tuple[datetime, str] | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> HistoryPageSlice: ...

    def add_feedback(
        self,
        analysis_id: str,
        request: FeedbackRequest,
        idempotency_key: str,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> FeedbackRecord: ...

    def purge_expired(self, now: datetime | None = None) -> PurgeResult: ...


def feedback_hash(analysis_id: str, request: FeedbackRequest) -> str:
    payload = {
        "analysis_id": analysis_id,
        "request": request.model_dump(mode="json"),
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_idempotency_key(value: str) -> None:
    if re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", value) is None:
        raise InvalidIdempotencyKeyError(value)
