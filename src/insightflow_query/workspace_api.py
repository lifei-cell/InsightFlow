from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from insightflow_agent.models import AnalysisHistoryPage, AnalysisRunRecord, AnalysisRunSummary
from insightflow_agent.security import AuthPrincipal, CursorError, HistoryCursorPosition
from insightflow_agent.workspace_models import (
    AnomalyCheckResult,
    AnomalyEventPage,
    AnomalySubscriptionRecord,
    AnomalySubscriptionRequest,
    FavoritePage,
    FavoriteRecord,
    FavoriteRequest,
    MetricExplanation,
    ShareCreated,
    SharedAnalysis,
    ShareRequest,
    ShareResolveRequest,
)
from insightflow_agent.workspace_service import AnalysisWorkspaceService
from insightflow_query.errors import QueryExecutionError, SemanticQueryError


def register_workspace_routes(
    app: FastAPI,
    authenticate: Callable[..., AuthPrincipal],
    workspace_service: Callable[[], AnalysisWorkspaceService],
) -> None:
    static_dir = Path(__file__).parent / "static"
    app.mount("/workbench-assets", StaticFiles(directory=static_dir), name="workbench-assets")

    @app.get("/workbench", include_in_schema=False)
    def workbench() -> FileResponse:
        return FileResponse(static_dir / "workbench.html")

    @app.get("/shared", include_in_schema=False)
    def shared_view() -> FileResponse:
        return FileResponse(static_dir / "shared.html")

    @app.get("/api/v1/agent/runs", response_model=AnalysisHistoryPage)
    def history(
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
        limit: int = 20,
        cursor: str | None = None,
    ) -> AnalysisHistoryPage:
        if not 1 <= limit <= 100:
            raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
        try:
            position = app.state.cursor_codec.decode_history(cursor, principal) if cursor else None
        except CursorError as exc:
            raise HTTPException(status_code=400, detail="invalid pagination cursor") from exc
        before = (position.before_created_at, position.before_analysis_id) if position is not None else None
        page = app.state.agent_store.list_history(limit, before, principal)
        next_cursor = None
        if page.has_more and page.items:
            last = page.items[-1]
            next_cursor = app.state.cursor_codec.encode_history(
                HistoryCursorPosition(
                    tenant_id=principal.tenant_id,
                    user_id=principal.user_id,
                    before_created_at=last.created_at,
                    before_analysis_id=last.analysis_id,
                )
            )
        return AnalysisHistoryPage(
            items=[AnalysisRunSummary.from_record(item) for item in page.items],
            next_cursor=next_cursor,
        )

    @app.get(
        "/api/v1/semantic/metrics/{metric_id}/explanation",
        response_model=MetricExplanation,
    )
    def explain_metric(
        metric_id: str,
        _principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> MetricExplanation:
        try:
            return workspace_service().explain_metric(metric_id)
        except SemanticQueryError as exc:
            raise HTTPException(status_code=404, detail="metric not found") from exc

    @app.put(
        "/api/v1/agent/runs/{analysis_id}/favorite",
        response_model=FavoriteRecord,
    )
    def favorite(
        analysis_id: UUID,
        request: FavoriteRequest,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> FavoriteRecord:
        run = _owned_run(app, analysis_id, principal)
        return workspace_service().favorite(run, request, principal)

    @app.get("/api/v1/agent/favorites", response_model=FavoritePage)
    def favorites(
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> FavoritePage:
        return FavoritePage(items=workspace_service().favorites(principal))

    @app.delete(
        "/api/v1/agent/runs/{analysis_id}/favorite",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_favorite(
        analysis_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> Response:
        if not app.state.workspace_store.delete_favorite(str(analysis_id), principal):
            raise HTTPException(status_code=404, detail="favorite not found")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/v1/agent/runs/{analysis_id}/export")
    def export_run(
        analysis_id: UUID,
        format: Literal["json", "csv", "markdown"] = "json",
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> Response:
        artifact = workspace_service().export(_owned_run(app, analysis_id, principal), format)
        return Response(
            content=artifact.content,
            media_type=artifact.media_type,
            headers={"Content-Disposition": f'attachment; filename="{artifact.filename}"'},
        )

    @app.post(
        "/api/v1/agent/runs/{analysis_id}/shares",
        response_model=ShareCreated,
        status_code=status.HTTP_201_CREATED,
    )
    def create_share(
        analysis_id: UUID,
        request: ShareRequest,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> ShareCreated:
        run = _owned_run(app, analysis_id, principal)
        return workspace_service().create_share(run, request.expires_days, principal)

    @app.post("/api/v1/shared/analyses/resolve", response_model=SharedAnalysis)
    def shared_analysis(request: ShareResolveRequest) -> SharedAnalysis:
        snapshot = workspace_service().resolve_share(request.token)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="shared analysis not found")
        return snapshot

    @app.delete(
        "/api/v1/agent/shares/{share_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def revoke_share(
        share_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> Response:
        if not app.state.workspace_store.revoke_share(share_id, principal):
            raise HTTPException(status_code=404, detail="shared analysis not found")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/api/v1/anomaly-subscriptions/check-due",
        response_model=list[AnomalyCheckResult],
    )
    def check_due_subscriptions(
        as_of: date,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> list[AnomalyCheckResult]:
        due = [
            item
            for item in app.state.workspace_store.list_subscriptions(principal, limit=20)
            if item.next_check_at <= datetime.now(UTC)
        ]
        try:
            return [
                workspace_service().check_subscription(item, principal, as_of)
                for item in due
            ]
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post(
        "/api/v1/anomaly-subscriptions",
        response_model=AnomalySubscriptionRecord,
        status_code=status.HTTP_201_CREATED,
    )
    def create_subscription(
        request: AnomalySubscriptionRequest,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnomalySubscriptionRecord:
        try:
            return workspace_service().create_subscription(request, principal)
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/anomaly-subscriptions", response_model=list[AnomalySubscriptionRecord])
    def subscriptions(
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> list[AnomalySubscriptionRecord]:
        return app.state.workspace_store.list_subscriptions(principal)

    @app.delete(
        "/api/v1/anomaly-subscriptions/{subscription_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_subscription(
        subscription_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> Response:
        if not app.state.workspace_store.delete_subscription(subscription_id, principal):
            raise HTTPException(status_code=404, detail="anomaly subscription not found")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/api/v1/anomaly-subscriptions/{subscription_id}/check",
        response_model=AnomalyCheckResult,
    )
    def check_subscription(
        subscription_id: UUID,
        as_of: date,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnomalyCheckResult:
        subscription = app.state.workspace_store.get_subscription(subscription_id, principal)
        if subscription is None:
            raise HTTPException(status_code=404, detail="anomaly subscription not found")
        try:
            return workspace_service().check_subscription(subscription, principal, as_of)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except SemanticQueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/v1/anomaly-events", response_model=AnomalyEventPage)
    def anomaly_events(
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnomalyEventPage:
        return AnomalyEventPage(items=app.state.workspace_store.list_anomaly_events(principal))


def _owned_run(
    app: FastAPI, analysis_id: UUID, principal: AuthPrincipal
) -> AnalysisRunRecord:
    run = app.state.agent_store.get_run(str(analysis_id), principal)
    if run is None:
        raise HTTPException(status_code=404, detail="analysis run not found")
    return run
