from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock
from uuid import UUID, uuid4

from .models import AgentResponse, AnalysisRunRecord, FeedbackRecord, FeedbackRequest
from .privacy import sanitize_agent_response, sanitize_feedback
from .security import INTERNAL_PRINCIPAL, AuthPrincipal
from .store import (
    HistoryPageSlice,
    IdempotencyConflictError,
    PurgeResult,
    RetentionPolicy,
    RunNotFoundError,
    RunPageSlice,
    SessionAccessDeniedError,
    feedback_hash,
    validate_idempotency_key,
)


class InMemoryAgentRunStore:
    def __init__(self, retention: RetentionPolicy | None = None) -> None:
        self.retention = retention or RetentionPolicy()
        self._runs: dict[str, AnalysisRunRecord] = {}
        self._session_runs: dict[UUID, list[str]] = {}
        self._session_owners: dict[UUID, AuthPrincipal] = {}
        self._session_expiry: dict[UUID, datetime] = {}
        self._feedback: dict[UUID, FeedbackRecord] = {}
        self._feedback_requests: dict[tuple[UUID, UUID, str], tuple[str, UUID]] = {}
        self._source_jobs: dict[UUID, str] = {}
        self._lock = Lock()

    def assert_session_access(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> None:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            owner = self._session_owners.get(session_id)
            if owner is not None and owner != principal:
                raise SessionAccessDeniedError(str(session_id))

    def record(
        self,
        response: AgentResponse,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
        source_job_id: UUID | None = None,
    ) -> AnalysisRunRecord:
        with self._lock:
            created_at = datetime.now(UTC)
            self._purge_locked(created_at)
            if source_job_id is not None and source_job_id in self._source_jobs:
                return self._runs[self._source_jobs[source_job_id]].model_copy(deep=True)
            owner = self._session_owners.get(response.session_id)
            if owner is not None and owner != principal:
                raise SessionAccessDeniedError(str(response.session_id))
            self._session_owners[response.session_id] = principal
            expires_at = self.retention.expires_at(created_at)
            self._session_expiry[response.session_id] = expires_at
            sanitized = sanitize_agent_response(response)
            run_ids = self._session_runs.setdefault(response.session_id, [])
            turn_index = max(
                (self._runs[analysis_id].turn_index for analysis_id in run_ids),
                default=0,
            ) + 1
            record = AnalysisRunRecord(
                analysis_id=response.analysis_id,
                session_id=response.session_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                turn_index=turn_index,
                question=sanitized.question,
                status=response.status,
                duration_ms=response.duration_ms,
                response=sanitized,
                versions=response.versions,
                created_at=created_at,
                expires_at=expires_at,
                source_job_id=source_job_id,
            )
            self._runs[record.analysis_id] = record
            if source_job_id is not None:
                self._source_jobs[source_job_id] = record.analysis_id
            run_ids.append(record.analysis_id)
            return record

    def latest_completed(
        self, session_id: UUID, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            owner = self._session_owners.get(session_id)
            if owner is not None and owner != principal:
                raise SessionAccessDeniedError(str(session_id))
            for analysis_id in reversed(self._session_runs.get(session_id, [])):
                record = self._runs[analysis_id]
                if record.status == "completed":
                    return record
        return None

    def get_run(
        self, analysis_id: str, principal: AuthPrincipal = INTERNAL_PRINCIPAL
    ) -> AnalysisRunRecord | None:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            record = self._runs.get(analysis_id)
            if record is None or (record.tenant_id, record.user_id) != (
                principal.tenant_id,
                principal.user_id,
            ):
                return None
            return record

    def list_runs(
        self,
        session_id: UUID,
        limit: int = 20,
        before_turn: int | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> RunPageSlice:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            owner = self._session_owners.get(session_id)
            if owner is not None and owner != principal:
                raise SessionAccessDeniedError(str(session_id))
            records = [self._runs[item] for item in reversed(self._session_runs.get(session_id, []))]
            if before_turn is not None:
                records = [record for record in records if record.turn_index < before_turn]
            return RunPageSlice(items=records[:limit], has_more=len(records) > limit)

    def add_feedback(
        self,
        analysis_id: str,
        request: FeedbackRequest,
        idempotency_key: str,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> FeedbackRecord:
        validate_idempotency_key(idempotency_key)
        request_hash = feedback_hash(analysis_id, request)
        lookup = (principal.tenant_id, principal.user_id, idempotency_key)
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            record = self._runs.get(analysis_id)
            if record is None or (record.tenant_id, record.user_id) != (
                principal.tenant_id,
                principal.user_id,
            ):
                raise RunNotFoundError(analysis_id)
            existing = self._feedback_requests.get(lookup)
            if existing is not None:
                if existing[0] != request_hash:
                    raise IdempotencyConflictError(idempotency_key)
                return self._feedback[existing[1]]
            sanitized = sanitize_feedback(request)
            feedback_id = uuid4()
            feedback = FeedbackRecord(
                feedback_id=feedback_id,
                analysis_id=analysis_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                idempotency_key=idempotency_key,
                rating=sanitized.rating,
                comment=sanitized.comment,
                correction=sanitized.correction,
                created_at=datetime.now(UTC),
                expires_at=record.expires_at,
            )
            self._feedback[feedback_id] = feedback
            self._feedback_requests[lookup] = (request_hash, feedback_id)
            return feedback

    def list_history(
        self,
        limit: int = 20,
        before: tuple[datetime, str] | None = None,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
    ) -> HistoryPageSlice:
        with self._lock:
            self._purge_locked(datetime.now(UTC))
            records = sorted(
                (
                    record
                    for record in self._runs.values()
                    if (record.tenant_id, record.user_id)
                    == (principal.tenant_id, principal.user_id)
                ),
                key=lambda record: (record.created_at, record.analysis_id),
                reverse=True,
            )
            if before is not None:
                records = [
                    record
                    for record in records
                    if (record.created_at, record.analysis_id) < before
                ]
            return HistoryPageSlice(items=records[:limit], has_more=len(records) > limit)

    def purge_expired(self, now: datetime | None = None) -> PurgeResult:
        with self._lock:
            return self._purge_locked(now or datetime.now(UTC))

    def _purge_locked(self, now: datetime) -> PurgeResult:
        expired_sessions = {
            session_id for session_id, expires_at in self._session_expiry.items() if expires_at <= now
        }
        expired_runs = {
            analysis_id
            for analysis_id, record in self._runs.items()
            if record.expires_at <= now or record.session_id in expired_sessions
        }
        expired_feedback = {
            feedback_id
            for feedback_id, record in self._feedback.items()
            if record.expires_at <= now or record.analysis_id in expired_runs
        }
        for feedback_id in expired_feedback:
            self._feedback.pop(feedback_id, None)
        self._feedback_requests = {
            key: value for key, value in self._feedback_requests.items() if value[1] not in expired_feedback
        }
        for analysis_id in expired_runs:
            self._runs.pop(analysis_id, None)
        self._source_jobs = {
            job_id: analysis_id
            for job_id, analysis_id in self._source_jobs.items()
            if analysis_id not in expired_runs
        }
        for session_id, run_ids in list(self._session_runs.items()):
            remaining = [analysis_id for analysis_id in run_ids if analysis_id not in expired_runs]
            if session_id in expired_sessions:
                self._session_runs.pop(session_id, None)
            else:
                self._session_runs[session_id] = remaining
        for session_id in expired_sessions:
            self._session_owners.pop(session_id, None)
            self._session_expiry.pop(session_id, None)
        return PurgeResult(
            sessions=len(expired_sessions),
            runs=len(expired_runs),
            feedback=len(expired_feedback),
        )
