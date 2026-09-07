from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .catalog import DatasetDefinition, MetricDefinition, SemanticCatalog
from .errors import SemanticQueryError
from .models import AnalysisRequest, CompareRequest, DrillDownRequest, SemanticFilter, SortSpec


@dataclass(frozen=True)
class QueryPlan:
    kind: Literal["query", "compare", "drill_down"]
    sql: str
    parameters: tuple[Any, ...]
    metric_ids: tuple[str, ...]
    source_relation: str
    output_fields: tuple[str, ...]


class SemanticSqlCompiler:
    def __init__(self, catalog: SemanticCatalog):
        self.catalog = catalog

    @staticmethod
    def _alias(name: str) -> str:
        return f'"{name}"'

    def _resolve(
        self, metric_ids: list[str], dimensions: list[str], filters: list[SemanticFilter]
    ) -> tuple[list[MetricDefinition], DatasetDefinition]:
        if len(set(metric_ids)) != len(metric_ids):
            raise SemanticQueryError("metric ids must be unique")
        metrics = [self.catalog.metric(metric_id) for metric_id in metric_ids]
        dataset = self.catalog.dataset_for(metric_ids)
        self.catalog.validate_dimensions(metrics, dimensions)
        self.catalog.validate_dimensions(metrics, [item.dimension for item in filters])
        return metrics, dataset

    @staticmethod
    def _where_filters(
        dataset: DatasetDefinition, filters: list[SemanticFilter]
    ) -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        for item in filters:
            expression = dataset.dimensions[item.dimension]
            if item.operator == "eq":
                clauses.append(f"{expression} = %s")
            elif item.operator == "neq":
                clauses.append(f"{expression} <> %s")
            elif item.operator == "in":
                clauses.append(f"{expression} = ANY(%s)")
            else:
                clauses.append(f"{expression} <> ALL(%s)")
            parameters.append(item.value)
        return clauses, parameters

    def _order_by(self, specs: list[SortSpec], allowed: set[str], default_field: str) -> str:
        selected = specs or [SortSpec(field=default_field, direction="desc")]
        invalid = [spec.field for spec in selected if spec.field not in allowed]
        if invalid:
            raise SemanticQueryError(f"order_by fields are not selected outputs: {invalid}")
        return ", ".join(f"{self._alias(spec.field)} {spec.direction.upper()}" for spec in selected)

    def compile_query(self, request: AnalysisRequest) -> QueryPlan:
        metrics, dataset = self._resolve(request.metrics, request.dimensions, request.filters)
        dimensions = [f"{dataset.dimensions[name]} AS {self._alias(name)}" for name in request.dimensions]
        metric_columns = [f"{metric.expression} AS {self._alias(metric.id)}" for metric in metrics]
        clauses = [f"{dataset.time_field} BETWEEN %s AND %s"]
        filter_clauses, filter_parameters = self._where_filters(dataset, request.filters)
        clauses.extend(filter_clauses)
        group_by = ""
        if dimensions:
            group_by = "\nGROUP BY " + ", ".join(str(index) for index in range(1, len(dimensions) + 1))
        allowed = set(request.dimensions) | set(request.metrics)
        order_by = self._order_by(request.order_by, allowed, request.metrics[0])
        sql = (
            "SELECT "
            + ",\n       ".join(dimensions + metric_columns)
            + f"\nFROM {dataset.relation}\nWHERE "
            + "\n  AND ".join(clauses)
            + group_by
            + f"\nORDER BY {order_by}\nLIMIT %s"
        )
        parameters = (request.time_range.start, request.time_range.end, *filter_parameters, request.limit)
        return QueryPlan(
            kind="query",
            sql=sql,
            parameters=parameters,
            metric_ids=tuple(request.metrics),
            source_relation=dataset.relation,
            output_fields=tuple(request.dimensions + request.metrics),
        )

    def compile_compare(
        self, request: CompareRequest, kind: Literal["compare", "drill_down"] = "compare"
    ) -> QueryPlan:
        metrics, dataset = self._resolve([request.metric], request.dimensions, request.filters)
        metric = metrics[0]
        dimension_select = [
            f"{dataset.dimensions[name]} AS {self._alias(name)}" for name in request.dimensions
        ]
        dimension_names = [self._alias(name) for name in request.dimensions]
        filter_clauses, filter_parameters = self._where_filters(dataset, request.filters)
        scoped_where = [
            f"(({dataset.time_field} BETWEEN %s AND %s) OR ({dataset.time_field} BETWEEN %s AND %s))",
            *filter_clauses,
        ]
        aggregated_group = dimension_names + ["period"]
        pivot_group = "\n  GROUP BY " + ", ".join(dimension_names) if dimension_names else ""
        final_dimensions = ", ".join(dimension_names)
        final_prefix = f"{final_dimensions},\n       " if final_dimensions else ""
        scoped_dimensions = ",\n         ".join(dimension_select)
        scoped_prefix = f"{scoped_dimensions},\n         " if scoped_dimensions else ""
        aggregated_dimensions = ", ".join(dimension_names)
        aggregated_prefix = f"{aggregated_dimensions}, " if aggregated_dimensions else ""
        baseline_pivot = "COALESCE(MAX(metric_value) FILTER (WHERE period = 'baseline'), 0) AS baseline_value"
        sql = f"""WITH scoped AS (
  SELECT *,
         CASE
           WHEN {dataset.time_field} BETWEEN %s AND %s THEN 'current'
           WHEN {dataset.time_field} BETWEEN %s AND %s THEN 'baseline'
         END AS period
  FROM {dataset.relation}
  WHERE {" AND ".join(scoped_where)}
), aggregated AS (
  SELECT {scoped_prefix}period,
         {metric.expression} AS metric_value
  FROM scoped
  WHERE period IS NOT NULL
  GROUP BY {", ".join(str(index) for index in range(1, len(aggregated_group) + 1))}
), pivoted AS (
  SELECT {aggregated_prefix}{baseline_pivot},
         COALESCE(MAX(metric_value) FILTER (WHERE period = 'current'), 0) AS current_value
  FROM aggregated{pivot_group}
), compared AS (
  SELECT {final_prefix}baseline_value,
         current_value,
         current_value - baseline_value AS change,
         ABS(current_value - baseline_value) AS absolute_change,
         CASE WHEN baseline_value = 0 THEN NULL
              ELSE (current_value - baseline_value) / baseline_value END AS change_rate
  FROM pivoted
)
SELECT * FROM compared"""
        allowed = set(request.dimensions) | {
            "baseline_value",
            "current_value",
            "change",
            "absolute_change",
            "change_rate",
        }
        order_by = self._order_by(request.order_by, allowed, "absolute_change")
        sql += f"\nORDER BY {order_by}\nLIMIT %s"
        parameters = (
            request.current.start,
            request.current.end,
            request.baseline.start,
            request.baseline.end,
            request.current.start,
            request.current.end,
            request.baseline.start,
            request.baseline.end,
            *filter_parameters,
            request.limit,
        )
        return QueryPlan(
            kind=kind,
            sql=sql,
            parameters=parameters,
            metric_ids=(request.metric,),
            source_relation=dataset.relation,
            output_fields=tuple(
                request.dimensions
                + ["baseline_value", "current_value", "change", "absolute_change", "change_rate"]
            ),
        )

    def compile_drill_down(self, request: DrillDownRequest) -> QueryPlan:
        if request.baseline:
            compare = CompareRequest(
                metric=request.metric,
                dimensions=[request.dimension],
                current=request.current,
                baseline=request.baseline,
                filters=request.filters,
                order_by=request.order_by,
                limit=request.limit,
            )
            return self.compile_compare(compare, kind="drill_down")
        query = AnalysisRequest(
            metrics=[request.metric],
            dimensions=[request.dimension],
            time_range=request.current,
            filters=request.filters,
            order_by=request.order_by,
            limit=request.limit,
        )
        plan = self.compile_query(query)
        return QueryPlan(
            kind="drill_down",
            sql=plan.sql,
            parameters=plan.parameters,
            metric_ids=plan.metric_ids,
            source_relation=plan.source_relation,
            output_fields=plan.output_fields,
        )
