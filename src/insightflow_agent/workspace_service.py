from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from insightflow_query.catalog import SemanticCatalog
from insightflow_query.models import CompareRequest, TimeRange
from insightflow_query.service import SemanticQueryService

from .models import AnalysisRunRecord, AnalysisRunSummary
from .privacy import mask_text
from .security import AuthPrincipal
from .store import AgentRunStore
from .workspace_models import (
    AnomalyCheckResult,
    AnomalySubscriptionRecord,
    AnomalySubscriptionRequest,
    FavoriteRecord,
    FavoriteRequest,
    FavoriteView,
    MetricExplanation,
    ShareCreated,
    SharedAnalysis,
)
from .workspace_store import WorkspaceStore


@dataclass(frozen=True)
class ExportArtifact:
    media_type: str
    filename: str
    content: str


class AnalysisWorkspaceService:
    def __init__(
        self,
        catalog: SemanticCatalog,
        runs: AgentRunStore,
        workspace: WorkspaceStore,
        query: SemanticQueryService | None = None,
    ) -> None:
        self.catalog = catalog
        self.runs = runs
        self.workspace = workspace
        self.query = query

    def favorite(
        self,
        run: AnalysisRunRecord,
        request: FavoriteRequest,
        principal: AuthPrincipal,
    ) -> FavoriteRecord:
        note = mask_text(request.note).strip() if request.note else None
        return self.workspace.save_favorite(
            FavoriteRecord(
                analysis_id=run.analysis_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                note=note,
                created_at=datetime.now(UTC),
            )
        )

    def favorites(self, principal: AuthPrincipal) -> list[FavoriteView]:
        result: list[FavoriteView] = []
        for favorite in self.workspace.list_favorites(principal):
            run = self.runs.get_run(favorite.analysis_id, principal)
            if run is not None:
                result.append(
                    FavoriteView(
                        favorite=favorite,
                        run=AnalysisRunSummary.from_record(run),
                    )
                )
        return result

    def create_share(
        self,
        run: AnalysisRunRecord,
        expires_days: int,
        principal: AuthPrincipal,
    ) -> ShareCreated:
        now = datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        expires_at = min(run.expires_at, now + timedelta(days=expires_days))
        snapshot = SharedAnalysis(
            share_id=uuid4(),
            analysis_id=run.analysis_id,
            question=run.question,
            status=run.status,
            intent=run.response.intent,
            answer=run.response.answer,
            evidence=run.response.evidence,
            versions=run.versions,
            created_at=now,
            expires_at=expires_at,
        )
        self.workspace.save_share(_token_hash(token), snapshot, principal)
        return ShareCreated(
            share_id=snapshot.share_id,
            token=token,
            expires_at=snapshot.expires_at,
        )

    def resolve_share(self, token: str) -> SharedAnalysis | None:
        if not 32 <= len(token) <= 128:
            return None
        return self.workspace.resolve_share(_token_hash(token))

    def explain_metric(self, metric_id: str) -> MetricExplanation:
        return MetricExplanation(
            metric=self.catalog.context(metric_id),
            timezone=str(self.catalog.raw["timezone"]),
            catalog_version=str(self.catalog.raw["version"]),
            catalog_hash=self.catalog.hash,
        )

    def export(self, run: AnalysisRunRecord, format_name: str) -> ExportArtifact:
        if format_name == "json":
            content = json.dumps(run.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
            return ExportArtifact("application/json", f"analysis-{run.analysis_id}.json", content)
        if format_name == "csv":
            output = io.StringIO(newline="")
            writer = csv.DictWriter(
                output,
                fieldnames=(
                    "claim_id",
                    "metric_id",
                    "label",
                    "value",
                    "unit",
                    "source_field",
                    "evidence_id",
                ),
            )
            writer.writeheader()
            for claim in run.response.answer.claims if run.response.answer else []:
                writer.writerow(
                    {
                        "claim_id": claim.claim_id,
                        "metric_id": claim.metric_id,
                        "label": claim.label,
                        "value": claim.value,
                        "unit": claim.unit,
                        "source_field": claim.source_field,
                        "evidence_id": claim.evidence_id,
                    }
                )
            return ExportArtifact(
                "text/csv; charset=utf-8", f"analysis-{run.analysis_id}.csv", output.getvalue()
            )
        if format_name == "markdown":
            answer = run.response.answer
            lines = [f"# {run.question}", "", f"状态：{run.status}", ""]
            if answer is not None:
                lines.extend(["## 结论", "", answer.summary, "", "## 发现", ""])
                lines.extend(f"- {finding.text}" for finding in answer.findings)
            lines.extend(["", "## 验证信息", ""])
            lines.extend(
                f"- `{item.evidence_id}` / `{item.evidence_hash}` / {item.row_count} 行"
                for item in run.response.evidence
            )
            lines.extend(
                [
                    "",
                    f"模型：`{run.versions.model_id}@{run.versions.model_version}`",
                    f"Prompt：`{run.versions.prompt_id}@{run.versions.prompt_version}`",
                    f"目录哈希：`{run.versions.catalog_hash}`",
                    "",
                ]
            )
            return ExportArtifact(
                "text/markdown; charset=utf-8", f"analysis-{run.analysis_id}.md", "\n".join(lines)
            )
        raise ValueError("format must be json, csv or markdown")

    def create_subscription(
        self,
        request: AnomalySubscriptionRequest,
        principal: AuthPrincipal,
    ) -> AnomalySubscriptionRecord:
        self.catalog.metric(request.metric_id)
        now = datetime.now(UTC)
        return self.workspace.save_subscription(
            AnomalySubscriptionRecord(
                subscription_id=uuid4(),
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                name=mask_text(request.name),
                metric_id=request.metric_id,
                direction=request.direction,
                threshold_percent=request.threshold_percent,
                interval_hours=request.interval_hours,
                next_check_at=now,
                created_at=now,
            )
        )

    def check_subscription(
        self,
        subscription: AnomalySubscriptionRecord,
        principal: AuthPrincipal,
        as_of: date,
    ) -> AnomalyCheckResult:
        if self.query is None:
            raise RuntimeError("semantic query service is unavailable")
        current = TimeRange(start=as_of - timedelta(days=29), end=as_of)
        baseline = TimeRange(start=as_of - timedelta(days=59), end=as_of - timedelta(days=30))
        response = self.query.compare(
            CompareRequest(metric=subscription.metric_id, current=current, baseline=baseline)
        )
        row = response.data[0] if response.data else {}
        current_value = float(row.get("current_value", 0))
        baseline_value = float(row.get("baseline_value", 0))
        change_percent = _change_percent(current_value, baseline_value)
        triggered = _is_triggered(
            change_percent,
            subscription.direction,
            subscription.threshold_percent,
        )
        checked_at = datetime.now(UTC)
        result = AnomalyCheckResult(
            event_id=uuid4(),
            subscription_id=subscription.subscription_id,
            metric_id=subscription.metric_id,
            current=current,
            baseline=baseline,
            current_value=current_value,
            baseline_value=baseline_value,
            change_percent=change_percent,
            triggered=triggered,
            checked_at=checked_at,
        )
        return self.workspace.save_anomaly_check(
            result,
            principal,
            checked_at + timedelta(hours=subscription.interval_hours),
        )


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _change_percent(current: float, baseline: float) -> float:
    if baseline == 0:
        return 0.0 if current == 0 else 1000.0
    return round((current - baseline) * 100 / abs(baseline), 6)


def _is_triggered(change: float, direction: str, threshold: float) -> bool:
    if direction == "increase":
        return change >= threshold
    if direction == "decrease":
        return change <= -threshold
    return abs(change) >= threshold
