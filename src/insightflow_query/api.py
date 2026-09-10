from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Response

from insightflow_agent.intent_resolver import IntentResolver, build_runtime_intent_resolver
from insightflow_agent.job_service import AnalysisJobManager
from insightflow_agent.job_store import AnalysisJobStore
from insightflow_agent.job_store_memory import InMemoryAnalysisJobStore
from insightflow_agent.job_store_postgres import PostgresAnalysisJobStore
from insightflow_agent.models import (
    AgentRequest,
    AgentResponse,
    AnalysisRunPage,
    AnalysisRunRecord,
    FeedbackRecord,
    FeedbackRequest,
)
from insightflow_agent.planner import ControlledAnalysisPlanner
from insightflow_agent.privacy import sanitize_agent_response
from insightflow_agent.security import (
    AuthenticationConfigurationError,
    AuthenticationError,
    AuthPrincipal,
    BearerAuthenticator,
    CursorCodec,
    CursorError,
    CursorPosition,
    StaticBearerAuthenticator,
)
from insightflow_agent.service import ControlledAgentService
from insightflow_agent.store import (
    AgentRunStore,
    IdempotencyConflictError,
    InvalidIdempotencyKeyError,
    RetentionPolicy,
    RunNotFoundError,
    SessionAccessDeniedError,
    validate_idempotency_key,
)
from insightflow_agent.store_memory import InMemoryAgentRunStore
from insightflow_agent.store_postgres import PostgresAgentRunStore
from insightflow_agent.worker_metrics import (
    ObservedIntentResolver,
    ObservedQueryExecutor,
    WorkerMetrics,
)
from insightflow_agent.workspace_service import AnalysisWorkspaceService
from insightflow_agent.workspace_store import WorkspaceStore
from insightflow_agent.workspace_store_memory import InMemoryWorkspaceStore
from insightflow_agent.workspace_store_postgres import PostgresWorkspaceStore

from .catalog import SemanticCatalog
from .errors import QueryExecutionError, SemanticQueryError
from .executor import PostgresExecutor, QueryExecutor
from .job_api import register_analysis_job_routes
from .models import (
    AnalysisRequest,
    CompareRequest,
    DrillDownRequest,
    HealthResponse,
    ProviderHealthResponse,
    QueryResponse,
)
from .service import SemanticQueryService
from .workspace_api import register_workspace_routes


def create_app(
    executor: QueryExecutor | None = None,
    agent_store: AgentRunStore | None = None,
    job_store: AnalysisJobStore | None = None,
    job_manager: AnalysisJobManager | None = None,
    workspace_store: WorkspaceStore | None = None,
    intent_resolver: IntentResolver | None = None,
    authenticator: BearerAuthenticator | None = None,
    cursor_codec: CursorCodec | None = None,
    embedded_job_worker: bool | None = None,
    worker_metrics: WorkerMetrics | None = None,
) -> FastAPI:
    catalog = SemanticCatalog.load()
    configured_resolver = intent_resolver or build_runtime_intent_resolver(catalog)
    configured_executor = executor
    if configured_executor is None:
        dsn = os.getenv("INSIGHTFLOW_DATABASE_DSN")
        timeout_ms = int(os.getenv("INSIGHTFLOW_STATEMENT_TIMEOUT_MS", "5000"))
        configured_executor = PostgresExecutor(dsn, timeout_ms) if dsn else None

    app = FastAPI(
        title="InsightFlow Semantic Query Engine",
        version="0.5.0",
        description="Controlled natural-language agent and allowlisted semantic analytics API.",
    )
    app.state.catalog = catalog
    app.state.executor = configured_executor
    retention = RetentionPolicy(int(os.getenv("INSIGHTFLOW_AGENT_RETENTION_DAYS", "180")))
    app.state.agent_store = agent_store or (
        PostgresAgentRunStore(configured_executor.dsn, retention)
        if isinstance(configured_executor, PostgresExecutor)
        else InMemoryAgentRunStore(retention)
    )
    app.state.intent_resolver = configured_resolver
    app.state.authenticator = authenticator or StaticBearerAuthenticator.from_environment()
    app.state.cursor_codec = cursor_codec or CursorCodec.from_environment()
    app.state.workspace_store = workspace_store or (
        PostgresWorkspaceStore(configured_executor.dsn)
        if isinstance(configured_executor, PostgresExecutor)
        else InMemoryWorkspaceStore()
    )

    def authenticate(authorization: str | None = Header(default=None)) -> AuthPrincipal:
        token = None
        if authorization is not None:
            scheme, separator, credential = authorization.partition(" ")
            if separator and scheme.lower() == "bearer":
                token = credential
        try:
            return app.state.authenticator.authenticate(token)
        except AuthenticationConfigurationError as exc:
            raise HTTPException(status_code=503, detail="API authentication is not configured") from exc
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=401,
                detail="invalid bearer credentials",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    def service() -> SemanticQueryService:
        if app.state.executor is None:
            raise HTTPException(status_code=503, detail="INSIGHTFLOW_DATABASE_DSN is not configured")
        return SemanticQueryService(app.state.catalog, app.state.executor)

    def execute(operation: Callable[[SemanticQueryService], QueryResponse]) -> QueryResponse:
        try:
            return operation(service())
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    configured_worker_metrics = worker_metrics or (
        job_manager.metrics if job_manager is not None else WorkerMetrics()
    )
    app.state.worker_metrics = configured_worker_metrics

    def agent_service(*, observed: bool = False) -> ControlledAgentService:
        query_service = (
            SemanticQueryService(
                app.state.catalog,
                ObservedQueryExecutor(app.state.executor, configured_worker_metrics),
            )
            if observed and app.state.executor is not None
            else service()
        )
        resolver = (
            ObservedIntentResolver(app.state.intent_resolver, configured_worker_metrics)
            if observed
            else app.state.intent_resolver
        )
        return ControlledAgentService(
            resolver.parser,
            ControlledAnalysisPlanner(app.state.catalog),
            query_service,
            app.state.agent_store,
            resolver,
        )

    app.state.job_store = job_store or (
        PostgresAnalysisJobStore(configured_executor.dsn)
        if isinstance(configured_executor, PostgresExecutor)
        else InMemoryAnalysisJobStore()
    )
    owns_job_manager = job_manager is None
    if embedded_job_worker is None:
        embedded_job_worker = _embedded_worker_enabled(configured_executor)
    app.state.job_manager = job_manager or AnalysisJobManager(
        lambda: agent_service(observed=True),
        app.state.job_store,
        retention,
        max_workers=int(os.getenv("INSIGHTFLOW_AGENT_JOB_WORKERS", "2")),
        start_worker=embedded_job_worker,
        poll_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_POLL_SECONDS", "0.25")),
        lease_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_LEASE_SECONDS", "60")),
        heartbeat_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_HEARTBEAT_SECONDS", "10")),
        max_attempts=int(os.getenv("INSIGHTFLOW_AGENT_JOB_MAX_ATTEMPTS", "3")),
        retry_base_seconds=float(os.getenv("INSIGHTFLOW_AGENT_JOB_RETRY_BASE_SECONDS", "1")),
        metrics=configured_worker_metrics,
    )
    if owns_job_manager:
        app.router.add_event_handler("shutdown", app.state.job_manager.shutdown)
    register_analysis_job_routes(app, authenticate, service)

    def analysis_workspace() -> AnalysisWorkspaceService:
        query_service = (
            SemanticQueryService(app.state.catalog, app.state.executor)
            if app.state.executor is not None
            else None
        )
        return AnalysisWorkspaceService(
            app.state.catalog,
            app.state.agent_store,
            app.state.workspace_store,
            query_service,
        )

    register_workspace_routes(app, authenticate, analysis_workspace)

    @app.get("/metrics", include_in_schema=False)
    def worker_prometheus_metrics() -> Response:
        return Response(
            content=app.state.worker_metrics.render(),
            media_type="text/plain; version=0.0.4",
        )

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        database: Literal["ok", "unconfigured", "unavailable"] = (
            "unconfigured"
            if app.state.executor is None
            else "ok"
            if app.state.executor.health()
            else "unavailable"
        )
        return HealthResponse(
            status="ok" if database != "unavailable" else "not_ready",
            catalog_hash=app.state.catalog.hash,
            database=database,
            provider=_provider_health(app.state.intent_resolver),
        )

    @app.get("/api/v1/semantic/metrics")
    def metrics(_principal: AuthPrincipal = Depends(authenticate)) -> dict[str, Any]:  # noqa: B008
        return app.state.catalog.public_contract()

    @app.post("/api/v1/analytics/query", response_model=QueryResponse)
    def query(
        request: AnalysisRequest,
        _principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> QueryResponse:
        return execute(lambda query_service: query_service.query(request))

    @app.post("/api/v1/analytics/compare", response_model=QueryResponse)
    def compare(
        request: CompareRequest,
        _principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> QueryResponse:
        return execute(lambda query_service: query_service.compare(request))

    @app.post("/api/v1/analytics/drill-down", response_model=QueryResponse)
    def drill_down(
        request: DrillDownRequest,
        _principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> QueryResponse:
        return execute(lambda query_service: query_service.drill_down(request))

    @app.post("/api/v1/agent/analyze", response_model=AgentResponse)
    def agent_analyze(
        request: AgentRequest,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AgentResponse:
        try:
            return sanitize_agent_response(agent_service().analyze(request, principal))
        except SessionAccessDeniedError as exc:
            raise HTTPException(status_code=404, detail="agent session not found") from exc
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/v1/agent/runs/{analysis_id}", response_model=AnalysisRunRecord)
    def get_agent_run(
        analysis_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnalysisRunRecord:
        run = app.state.agent_store.get_run(str(analysis_id), principal)
        if run is None:
            raise HTTPException(status_code=404, detail="analysis run not found")
        return run

    @app.get("/api/v1/agent/sessions/{session_id}/runs", response_model=AnalysisRunPage)
    def list_agent_runs(
        session_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
        limit: int = 20,
        cursor: str | None = None,
    ) -> AnalysisRunPage:
        if not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
        try:
            app.state.agent_store.assert_session_access(session_id, principal)
            before_turn = (
                app.state.cursor_codec.decode(cursor, principal, session_id).before_turn
                if cursor is not None
                else None
            )
            page = app.state.agent_store.list_runs(
                session_id,
                limit,
                before_turn,
                principal,
            )
        except CursorError as exc:
            raise HTTPException(status_code=400, detail="invalid pagination cursor") from exc
        except SessionAccessDeniedError as exc:
            raise HTTPException(status_code=404, detail="agent session not found") from exc
        next_cursor = None
        if page.has_more and page.items:
            next_cursor = app.state.cursor_codec.encode(
                CursorPosition(
                    session_id=session_id,
                    tenant_id=principal.tenant_id,
                    user_id=principal.user_id,
                    before_turn=page.items[-1].turn_index,
                )
            )
        return AnalysisRunPage(items=page.items, next_cursor=next_cursor)

    @app.post("/api/v1/agent/runs/{analysis_id}/feedback", response_model=FeedbackRecord)
    def add_agent_feedback(
        analysis_id: UUID,
        request: FeedbackRequest,
        idempotency_key: str = Header(alias="Idempotency-Key"),
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> FeedbackRecord:
        try:
            validate_idempotency_key(idempotency_key)
        except InvalidIdempotencyKeyError as exc:
            raise HTTPException(status_code=400, detail="invalid idempotency key") from exc
        try:
            return app.state.agent_store.add_feedback(
                str(analysis_id),
                request,
                idempotency_key,
                principal,
            )
        except RunNotFoundError as exc:
            raise HTTPException(status_code=404, detail="analysis run not found") from exc
        except IdempotencyConflictError as exc:
            raise HTTPException(status_code=409, detail="idempotency key payload conflict") from exc

    return app


def _embedded_worker_enabled(executor: QueryExecutor | None) -> bool:
    configured = os.getenv("INSIGHTFLOW_AGENT_EMBEDDED_WORKER")
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return not isinstance(executor, PostgresExecutor)


def _provider_health(resolver: IntentResolver) -> ProviderHealthResponse:
    provider = resolver.provider
    rollout_method = getattr(resolver, "rollout_snapshot", None)
    rollout = rollout_method() if callable(rollout_method) else None
    if provider is None:
        reason = resolver.unavailable_reason
        status: Literal["unconfigured", "disabled", "unavailable"] = (
            "unconfigured"
            if resolver.requested_provider_id == "rules"
            else "disabled"
            if reason == "provider_egress_disabled"
            else "unavailable"
        )
        return ProviderHealthResponse(
            configured=False,
            status=status,
            provider_id=resolver.requested_provider_id,
            reason=reason,
            rollout=rollout,
        )
    health_method = getattr(provider, "health", None)
    governance_method = getattr(provider, "governance_snapshot", None)
    governance = governance_method() if callable(governance_method) else None
    if not callable(health_method):
        return ProviderHealthResponse(
            configured=True,
            status="unknown",
            provider_id=provider.provider_id,
            model_id=provider.model_id,
            model_version=provider.model_version,
            governance=governance,
            rollout=rollout,
        )
    health = health_method()
    return ProviderHealthResponse(
        configured=True,
        status=("disabled" if health.reason == "provider_egress_disabled" else health.status),
        provider_id=provider.provider_id,
        model_id=provider.model_id,
        model_version=provider.model_version,
        model_available=health.model_available,
        checked_at=health.checked_at,
        duration_ms=health.duration_ms,
        reason=health.reason,
        governance=governance,
        rollout=rollout,
    )


app = create_app()


def run() -> None:
    uvicorn.run(
        "insightflow_query.api:app",
        host="127.0.0.1",
        port=8000,
        reload=False,
        access_log=False,
    )
