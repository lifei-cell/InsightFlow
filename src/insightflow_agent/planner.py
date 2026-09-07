from __future__ import annotations

from insightflow_query.catalog import SemanticCatalog
from insightflow_query.models import SortSpec

from .lexicon import ROOT_CAUSE_DIMENSIONS, ROOT_CAUSE_DRIVERS
from .models import (
    AnalysisIntent,
    AnalysisPlan,
    AnalysisStep,
    CompareStep,
    DrillDownStep,
    FilterBinding,
    QueryStep,
)


class ControlledAnalysisPlanner:
    def __init__(self, catalog: SemanticCatalog):
        self.catalog = catalog

    def create_plan(self, intent: AnalysisIntent) -> AnalysisPlan:
        if intent.kind == "query":
            query_step = QueryStep(
                step_id="query_1",
                purpose="执行指标查询",
                metrics=intent.metric_ids,
                dimensions=intent.dimensions,
                time_range=intent.current,
                filters=intent.filters,
                order_by=[SortSpec(field=intent.metric_ids[0], direction=intent.sort_direction)],
            )
            return AnalysisPlan(intent=intent, steps=[query_step])

        metric_id = intent.metric_ids[0]
        assert intent.baseline is not None
        if intent.kind == "compare":
            compare_step = CompareStep(
                step_id="compare_1",
                purpose="比较当前期与基准期",
                metric=metric_id,
                dimensions=intent.dimensions,
                current=intent.current,
                baseline=intent.baseline,
                filters=intent.filters,
                order_by=self._change_order(intent),
            )
            return AnalysisPlan(intent=intent, steps=[compare_step])

        return AnalysisPlan(intent=intent, steps=self._root_cause_steps(intent))

    def _root_cause_steps(self, intent: AnalysisIntent) -> list[AnalysisStep]:
        metric_id = intent.metric_ids[0]
        metric = self.catalog.metric(metric_id)
        baseline = intent.baseline
        assert baseline is not None
        steps: list[AnalysisStep] = [
            CompareStep(
                step_id="root_overall",
                purpose="确认指标总体变化",
                metric=metric_id,
                current=intent.current,
                baseline=baseline,
                filters=intent.filters,
            )
        ]
        fixed_dimensions = {item.dimension for item in intent.filters}
        candidates = intent.dimensions or list(ROOT_CAUSE_DIMENSIONS[metric.dataset])
        dimensions = [
            dimension
            for dimension in candidates
            if dimension not in fixed_dimensions and metric.supports(dimension)
        ][:3]
        prior_steps: list[tuple[str, str]] = []
        for index, dimension in enumerate(dimensions, start=1):
            bindings = [
                FilterBinding(dimension=field, source_step_id=step_id, source_field=field)
                for step_id, field in prior_steps
            ]
            step_id = f"root_{index}_{dimension}"
            steps.append(
                DrillDownStep(
                    step_id=step_id,
                    purpose=f"按{dimension}定位变化贡献",
                    metric=metric_id,
                    dimension=dimension,
                    current=intent.current,
                    baseline=baseline,
                    filters=intent.filters,
                    filter_bindings=bindings,
                    order_by=self._change_order(intent),
                )
            )
            prior_steps.append((step_id, dimension))
        driver_bindings = [
            FilterBinding(dimension=field, source_step_id=step_id, source_field=field)
            for step_id, field in prior_steps
        ]
        for driver_metric_id in ROOT_CAUSE_DRIVERS.get(metric_id, ()):
            steps.append(
                CompareStep(
                    step_id=f"driver_{driver_metric_id}",
                    purpose=f"验证{driver_metric_id}驱动方向",
                    metric=driver_metric_id,
                    current=intent.current,
                    baseline=baseline,
                    filters=intent.filters,
                    filter_bindings=driver_bindings,
                )
            )
        return steps

    @staticmethod
    def _change_order(intent: AnalysisIntent) -> list[SortSpec]:
        if intent.change_direction == "decrease":
            return [SortSpec(field="change", direction="asc")]
        if intent.change_direction == "increase":
            return [SortSpec(field="change", direction="desc")]
        return [SortSpec(field="absolute_change", direction="desc")]
