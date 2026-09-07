from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TypeGuard

from insightflow_query.catalog import SemanticCatalog

from .models import (
    AgentAnswer,
    AnalysisIntent,
    EvidenceReference,
    ExecutedStep,
    GroundedFinding,
    NumericClaim,
)

DRIVER_PATH_LABELS = {
    "discount_rate": {"increase": "促销折扣率上升", "decrease": "促销折扣率下降"},
    "gross_margin": {"increase": "毛利率上升", "decrease": "毛利率下降"},
}


def _period_label(start: date, end: date) -> str:
    if start.year == end.year and start.month == end.month and start.day == 1:
        return f"{start.year}年{start.month}月"
    return f"{start.isoformat()} 至 {end.isoformat()}"


def _display(value: int | float | Decimal, unit: str) -> str:
    numeric = Decimal(str(value))
    if unit == "ratio":
        return f"{numeric * 100:.2f}%"
    if unit in {"CNY", "CNY_per_order", "CNY_per_customer"}:
        return f"{numeric:,.2f} 元"
    if unit == "count":
        return f"{numeric:,.0f}"
    return f"{numeric:,.4f}".rstrip("0").rstrip(".")


class GroundedAnswerBuilder:
    def __init__(self, catalog: SemanticCatalog):
        self.catalog = catalog

    def build(
        self,
        intent: AnalysisIntent,
        traces: list[ExecutedStep],
        evidence: list[EvidenceReference],
    ) -> AgentAnswer:
        if not traces or not traces[0].response.data:
            return AgentAnswer(summary="指定时间与筛选范围内没有可用数据。")
        evidence_by_step = {item.step_id: item.evidence_id for item in evidence}
        if intent.kind == "query":
            return self._query_answer(intent, traces[0], evidence_by_step[traces[0].step_id])
        if intent.kind == "compare":
            return self._compare_answer(intent, traces[0], evidence_by_step[traces[0].step_id])
        return self._root_cause_answer(intent, traces, evidence_by_step)

    def _query_answer(self, intent: AnalysisIntent, trace: ExecutedStep, evidence_id: str) -> AgentAnswer:
        row = trace.response.data[0]
        selector = self._selector(row, intent.dimensions)
        claims: list[NumericClaim] = []
        for metric_id in intent.metric_ids:
            value = row.get(metric_id)
            if self._is_numeric(value):
                metric = self.catalog.metric(metric_id)
                claims.append(
                    self._claim(
                        len(claims) + 1,
                        metric_id,
                        metric.name,
                        value,
                        metric.unit,
                        metric_id,
                        selector,
                        evidence_id,
                    )
                )
        if not claims:
            return AgentAnswer(summary="查询已执行，但首行没有可报告的数值结果。")
        scope = "、".join(f"{key}={value}" for key, value in selector.items())
        prefix = f"{scope}，" if scope else ""
        values = "；".join(f"{claim.label}为{_display(claim.value, claim.unit)}" for claim in claims)
        summary = f"{_period_label(intent.current.start, intent.current.end)}：{prefix}{values}。"
        return AgentAnswer(
            summary=summary,
            summary_claim_ids=[claim.claim_id for claim in claims],
            claims=claims,
        )

    def _compare_answer(self, intent: AnalysisIntent, trace: ExecutedStep, evidence_id: str) -> AgentAnswer:
        row = trace.response.data[0]
        metric = self.catalog.metric(intent.metric_ids[0])
        selector = self._selector(row, intent.dimensions)
        claims = self._comparison_claims(metric.id, metric.name, metric.unit, row, selector, evidence_id)
        if not claims:
            return AgentAnswer(summary="周期对比已执行，但没有可报告的数值结果。")
        current = self._claim_by_field(claims, "current_value")
        change = self._claim_by_field(claims, "change")
        scope = "、".join(f"{key}={value}" for key, value in selector.items())
        prefix = f"{scope}，" if scope else ""
        summary = (
            f"{prefix}{metric.name}在{_period_label(intent.current.start, intent.current.end)}为"
            f"{_display(current.value, current.unit)}，较基准期变化{_display(change.value, change.unit)}。"
        )
        return AgentAnswer(
            summary=summary,
            summary_claim_ids=[claim.claim_id for claim in claims],
            claims=claims,
        )

    def _root_cause_answer(
        self,
        intent: AnalysisIntent,
        traces: list[ExecutedStep],
        evidence_by_step: dict[str, str],
    ) -> AgentAnswer:
        metric = self.catalog.metric(intent.metric_ids[0])
        assert intent.baseline is not None
        overall = traces[0].response.data[0]
        claims = self._comparison_claims(
            metric.id, metric.name, metric.unit, overall, {}, evidence_by_step[traces[0].step_id]
        )
        overall_claim_ids = [claim.claim_id for claim in claims]
        findings: list[GroundedFinding] = []
        path: list[str] = [intent.current.start.strftime("%Y-%m")]
        for trace in traces[1:]:
            if not trace.response.data:
                break
            row = trace.response.data[0]
            if trace.operation == "compare":
                driver_metric = trace.response.metric_context[0]
                driver_claims = self._comparison_claims(
                    driver_metric.id,
                    driver_metric.name,
                    driver_metric.unit,
                    row,
                    {},
                    evidence_by_step[trace.step_id],
                    start_index=len(claims) + 1,
                )
                claims.extend(driver_claims)
                change_claim = self._claim_by_field(driver_claims, "change")
                change_value = Decimal(str(change_claim.value))
                direction = "increase" if change_value > 0 else "decrease" if change_value < 0 else None
                path_label = (
                    DRIVER_PATH_LABELS.get(driver_metric.id, {}).get(direction) if direction else None
                )
                if path_label:
                    path.append(path_label)
                current_claim = self._claim_by_field(driver_claims, "current_value")
                findings.append(
                    GroundedFinding(
                        text=(
                            f"{driver_metric.name}当前值为"
                            f"{_display(current_claim.value, current_claim.unit)}，"
                            f"较基准期变化{_display(change_claim.value, change_claim.unit)}。"
                        ),
                        claim_ids=[claim.claim_id for claim in driver_claims],
                    )
                )
                continue
            dimensions = [field for field in row if field not in self._comparison_fields()]
            if not dimensions:
                continue
            dimension = dimensions[0]
            path.append(str(row[dimension]))
            value = row.get("change")
            if not self._is_numeric(value):
                continue
            claim = self._claim(
                len(claims) + 1,
                metric.id,
                f"{dimension}变化贡献",
                value,
                metric.unit,
                "change",
                {dimension: str(row[dimension])},
                evidence_by_step[trace.step_id],
            )
            claims.append(claim)
            findings.append(
                GroundedFinding(
                    text=(
                        f"{dimension}={row[dimension]}，"
                        f"{metric.name}变化{_display(claim.value, claim.unit)}。"
                    ),
                    claim_ids=[claim.claim_id],
                )
            )
        change = self._claim_by_field(claims, "change")
        path_text = " → ".join(path) if path else "未定位到可继续下钻的维度"
        summary = (
            f"{metric.name}在{_period_label(intent.current.start, intent.current.end)}较"
            f"{_period_label(intent.baseline.start, intent.baseline.end)}变化"
            f"{_display(change.value, change.unit)}；根因下钻路径：{path_text}。"
        )
        return AgentAnswer(
            summary=summary,
            summary_claim_ids=overall_claim_ids,
            findings=findings,
            claims=claims,
        )

    def _comparison_claims(
        self,
        metric_id: str,
        metric_name: str,
        unit: str,
        row: dict,
        selector: dict[str, str | int | float],
        evidence_id: str,
        start_index: int = 1,
    ) -> list[NumericClaim]:
        labels = {
            "baseline_value": "基准期值",
            "current_value": "当前期值",
            "change": "变化值",
            "change_rate": "变化率",
        }
        claims: list[NumericClaim] = []
        for field, label in labels.items():
            value = row.get(field)
            if self._is_numeric(value):
                claims.append(
                    self._claim(
                        start_index + len(claims),
                        metric_id,
                        f"{metric_name}{label}",
                        value,
                        "ratio" if field == "change_rate" else unit,
                        field,
                        selector,
                        evidence_id,
                    )
                )
        return claims

    @staticmethod
    def _claim(
        index: int,
        metric_id: str,
        label: str,
        value: int | float | Decimal,
        unit: str,
        source_field: str,
        selector: dict[str, str | int | float],
        evidence_id: str,
    ) -> NumericClaim:
        return NumericClaim(
            claim_id=f"claim_{index}",
            metric_id=metric_id,
            label=label,
            value=value,
            unit=unit,
            source_field=source_field,
            selector=selector,
            evidence_id=evidence_id,
        )

    @staticmethod
    def _selector(row: dict, dimensions: list[str]) -> dict[str, str | int | float]:
        selector: dict[str, str | int | float] = {}
        for dimension in dimensions:
            if dimension not in row:
                continue
            value = row[dimension]
            selector[dimension] = value if isinstance(value, (str, int, float)) else str(value)
        return selector

    @staticmethod
    def _is_numeric(value: object) -> TypeGuard[int | float | Decimal]:
        return not isinstance(value, bool) and isinstance(value, (int, float, Decimal))

    @staticmethod
    def _comparison_fields() -> set[str]:
        return {"baseline_value", "current_value", "change", "absolute_change", "change_rate"}

    @staticmethod
    def _claim_by_field(claims: list[NumericClaim], field: str) -> NumericClaim:
        return next(claim for claim in claims if claim.source_field == field)
