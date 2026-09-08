from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException

from insightflow_agent.intent_resolver import HybridIntentResolver, build_intent_resolver
from insightflow_agent.models import (
    AgentRequest,
    AgentResponse,
    AnalysisRunRecord,
    FeedbackRecord,
    FeedbackRequest,
)
from insightflow_agent.planner import ControlledAnalysisPlanner
from insightflow_agent.service import ControlledAgentService
from insightflow_agent.store import (
    AgentRunStore,
    InMemoryAgentRunStore,
    PostgresAgentRunStore,
    RunNotFoundError,
)

from .catalog import SemanticCatalog
from .errors import QueryExecutionError, SemanticQueryError
from .executor import PostgresExecutor, QueryExecutor
from .models import AnalysisRequest, CompareRequest, DrillDownRequest, HealthResponse, QueryResponse
from .service import SemanticQueryService


def create_app(
    executor: QueryExecutor | None = None,
    agent_store: AgentRunStore | None = None,
    intent_resolver: HybridIntentResolver | None = None,
) -> FastAPI:
    catalog = SemanticCatalog.load()
    configured_resolver = intent_resolver or build_intent_resolver(catalog)
    configured_executor = executor
    if configured_executor is None:
        dsn = os.getenv("INSIGHTFLOW_DATABASE_DSN")
        timeout_ms = int(os.getenv("INSIGHTFLOW_STATEMENT_TIMEOUT_MS", "5000"))
        configured_executor = PostgresExecutor(dsn, timeout_ms) if dsn else None

    app = FastAPI(
        title="InsightFlow Semantic Query Engine",
        version="0.4.1",
        description="Controlled natural-language agent and allowlisted semantic analytics API.",
    )
    app.state.catalog = catalog
    app.state.executor = configured_executor
    app.state.agent_store = agent_store or (
        PostgresAgentRunStore(configured_executor.dsn)
        if isinstance(configured_executor, PostgresExecutor)
        else InMemoryAgentRunStore()
    )
    app.state.intent_resolver = configured_resolver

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

    def agent_service() -> ControlledAgentService:
        query_service = service()
        return ControlledAgentService(
            app.state.intent_resolver.parser,
            ControlledAnalysisPlanner(app.state.catalog),
            query_service,
            app.state.agent_store,
            app.state.intent_resolver,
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
        )

    @app.get("/api/v1/semantic/metrics")
    def metrics() -> dict[str, Any]:
        return app.state.catalog.public_contract()

    @app.post("/api/v1/analytics/query", response_model=QueryResponse)
    def query(request: AnalysisRequest) -> QueryResponse:
        return execute(lambda query_service: query_service.query(request))

    @app.post("/api/v1/analytics/compare", response_model=QueryResponse)
    def compare(request: CompareRequest) -> QueryResponse:
        return execute(lambda query_service: query_service.compare(request))

    @app.post("/api/v1/analytics/drill-down", response_model=QueryResponse)
    def drill_down(request: DrillDownRequest) -> QueryResponse:
        return execute(lambda query_service: query_service.drill_down(request))

    @app.post("/api/v1/agent/analyze", response_model=AgentResponse)
    def agent_analyze(request: AgentRequest) -> AgentResponse:
        try:
            return agent_service().analyze(request)
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/v1/agent/runs/{analysis_id}", response_model=AnalysisRunRecord)
    def get_agent_run(analysis_id: UUID) -> AnalysisRunRecord:
        run = app.state.agent_store.get_run(str(analysis_id))
        if run is None:
            raise HTTPException(status_code=404, detail="analysis run not found")
        return run

    @app.get("/api/v1/agent/sessions/{session_id}/runs", response_model=list[AnalysisRunRecord])
    def list_agent_runs(session_id: UUID, limit: int = 20) -> list[AnalysisRunRecord]:
        if not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
        return app.state.agent_store.list_runs(session_id, limit)

    @app.post("/api/v1/agent/runs/{analysis_id}/feedback", response_model=FeedbackRecord)
    def add_agent_feedback(analysis_id: UUID, request: FeedbackRequest) -> FeedbackRecord:
        try:
            return app.state.agent_store.add_feedback(str(analysis_id), request)
        except RunNotFoundError as exc:
            raise HTTPException(status_code=404, detail="analysis run not found") from exc

    return app


app = create_app()


def run() -> None:
    uvicorn.run("insightflow_query.api:app", host="127.0.0.1", port=8000, reload=False)
