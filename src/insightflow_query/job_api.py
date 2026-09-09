from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, status

from insightflow_agent.job_models import (
    AnalysisJobRecord,
    AnalysisJobRequest,
    AnalysisJobRetryRequest,
)
from insightflow_agent.job_store import AnalysisJobNotFoundError, AnalysisJobRetryNotAllowedError
from insightflow_agent.security import AuthPrincipal
from insightflow_agent.store import SessionAccessDeniedError


def register_analysis_job_routes(
    app: FastAPI,
    authenticate: Callable[..., AuthPrincipal],
    ensure_service_ready: Callable[[], object],
) -> None:
    @app.post(
        "/api/v1/agent/jobs",
        response_model=AnalysisJobRecord,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def submit_analysis_job(
        request: AnalysisJobRequest,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnalysisJobRecord:
        ensure_service_ready()
        try:
            if request.session_id is not None:
                app.state.agent_store.assert_session_access(request.session_id, principal)
            return app.state.job_manager.submit(
                request.agent_request(),
                request.budget,
                principal,
            )
        except SessionAccessDeniedError as exc:
            raise HTTPException(status_code=404, detail="agent session not found") from exc

    @app.get("/api/v1/agent/jobs/{job_id}", response_model=AnalysisJobRecord)
    def get_analysis_job(
        job_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnalysisJobRecord:
        job = app.state.job_manager.get(job_id, principal)
        if job is None:
            raise HTTPException(status_code=404, detail="analysis job not found")
        return job

    @app.post(
        "/api/v1/agent/jobs/{job_id}/cancel",
        response_model=AnalysisJobRecord,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def cancel_analysis_job(
        job_id: UUID,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnalysisJobRecord:
        try:
            return app.state.job_manager.cancel(job_id, principal)
        except AnalysisJobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="analysis job not found") from exc

    @app.post(
        "/api/v1/agent/jobs/{job_id}/retry",
        response_model=AnalysisJobRecord,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def retry_analysis_job(
        job_id: UUID,
        request: AnalysisJobRetryRequest | None = None,
        principal: AuthPrincipal = Depends(authenticate),  # noqa: B008
    ) -> AnalysisJobRecord:
        try:
            return app.state.job_manager.retry(
                job_id,
                principal,
                request.budget if request is not None else None,
            )
        except AnalysisJobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="analysis job not found") from exc
        except AnalysisJobRetryNotAllowedError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"analysis job cannot be retried from status {exc}",
            ) from exc
