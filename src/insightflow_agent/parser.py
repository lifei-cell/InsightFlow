from __future__ import annotations

import re
from typing import Literal

from insightflow_query.catalog import MetricDefinition, SemanticCatalog
from insightflow_query.errors import SemanticQueryError
from insightflow_query.models import SemanticFilter, TimeRange

from .lexicon import DIMENSION_ALIASES, FILTER_VALUES, METRIC_ALIASES
from .models import AgentRequest, AnalysisIntent, Clarification
from .time_parser import comparison_baseline, extract_periods

ROOT_CAUSE_WORDS = (
    "为什么",
    "为何",
    "根因",
    "原因",
    "成因",
    "归因",
    "怎么回事",
    "怎么会",
    "追查",
    "来源",
)
COMPARE_WORDS = (
    "对比",
    "比较",
    "相比",
    "相较",
    "环比",
    "同比",
    "变化",
    "差异",
    "对照",
    "前期比",
    "增长",
    "上升",
    "下降",
    "下滑",
)
DECREASE_WORDS = ("下降", "下滑", "减少", "降低", "变差")
INCREASE_WORDS = ("增长", "上升", "增加", "提升", "变好")


def _alias_hits(text: str, aliases: dict[str, tuple[str, ...]]) -> list[str]:
    candidates: list[tuple[int, int, str]] = []
    for identifier, values in aliases.items():
        for alias in values:
            for match in re.finditer(re.escape(alias), text, flags=re.IGNORECASE):
                candidates.append((match.start(), match.end(), identifier))
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    occupied: list[tuple[int, int]] = []
    result: list[str] = []
    for start, end, identifier in candidates:
        if any(start < used_end and used_start < end for used_start, used_end in occupied):
            continue
        occupied.append((start, end))
        if identifier not in result:
            result.append(identifier)
    return result


def _grouped_dimensions(question: str) -> list[str]:
    dimensions: list[str] = []
    for dimension, aliases in DIMENSION_ALIASES.items():
        for alias in aliases:
            escaped = re.escape(alias)
            patterns = (
                rf"(?:按|各|每个|不同|哪个|哪一|分)\s*{escaped}",
                rf"{escaped}\s*(?:维度|分布|排名|排行|最高|最低|最多|最少|对比|比较)",
            )
            if any(re.search(pattern, question, flags=re.IGNORECASE) for pattern in patterns):
                dimensions.append(dimension)
                break
    if "趋势" in question and "month" not in dimensions and "date" not in dimensions:
        dimensions.append("month")
    return dimensions


def _filters(question: str) -> list[SemanticFilter]:
    normalized = question.casefold()
    filters: list[SemanticFilter] = []
    for dimension, values in FILTER_VALUES.items():
        for alias, canonical in values.items():
            if alias in normalized:
                filters.append(SemanticFilter(dimension=dimension, value=canonical))
                break
    return filters


class NaturalLanguageIntentParser:
    def __init__(self, catalog: SemanticCatalog):
        self.catalog = catalog

    def parse(
        self, request: AgentRequest, context: AnalysisIntent | None = None
    ) -> AnalysisIntent | Clarification:
        question = request.question.strip()
        metric_ids = _alias_hits(question, METRIC_ALIASES)
        if not metric_ids and context is not None:
            metric_ids = context.metric_ids
        if not metric_ids:
            return Clarification(
                code="metric_missing",
                message="请明确要分析的指标，例如 GMV、毛利、毛利率、退款率、CAC 或 CVR。",
                options=list(self.catalog.metrics),
            )

        kind = self._kind(question)
        if kind != "query" and len(metric_ids) != 1:
            return Clarification(
                code="metric_ambiguous",
                message="周期对比和根因分析每次只支持一个主指标，请选择一个指标。",
                options=metric_ids,
            )
        try:
            metrics = [self.catalog.metric(metric_id) for metric_id in metric_ids]
            self.catalog.dataset_for(metric_ids)
        except SemanticQueryError:
            return Clarification(
                code="metric_ambiguous",
                message="一次分析中的指标必须来自同一数据集，请缩小指标范围。",
                options=metric_ids,
            )

        effective_as_of = request.as_of or (context.current.end if context is not None else None)
        periods, unresolved_year = extract_periods(question, effective_as_of)
        if unresolved_year or (not periods and self._contains_relative_time(question)):
            return Clarification(
                code="time_ambiguous",
                message="相对或省略年份的时间需要提供 as_of，或者直接说明完整年月。",
                options=["2026年8月", "设置 as_of"],
            )
        if not periods and context is not None:
            periods = [context.current]
        if not periods:
            return Clarification(
                code="time_missing",
                message="请提供分析时间，例如 2026年8月或明确的起止日期。",
                options=["2026年8月", "2026-08-01 到 2026-08-31"],
            )
        if len(periods) > 2:
            return Clarification(
                code="time_ambiguous",
                message="一次分析最多接受当前期和基准期两个时间范围。",
                options=[],
            )

        periods.sort(key=lambda period: period.start)
        if kind == "query" and len(periods) == 2:
            if "趋势" not in question and not any(
                token in question for token in ("至", "到", "~", "～", "—")
            ):
                return Clarification(
                    code="time_ambiguous",
                    message="检测到两个时间范围，请说明是周期对比还是连续趋势查询。",
                    options=["对比两个周期", "查询连续趋势"],
                )
            current = TimeRange(start=periods[0].start, end=periods[-1].end)
            baseline = None
        else:
            current = periods[-1]
            baseline = periods[0] if len(periods) == 2 else None
        if kind != "query" and baseline is None:
            baseline = comparison_baseline(current, year_over_year="同比" in question)

        dimensions = _grouped_dimensions(question)
        filters = _filters(question)
        if not filters and context is not None and any(word in question for word in ("再", "继续", "那")):
            filters = context.filters
        unsupported = self._unsupported_dimensions(metrics, dimensions, filters)
        if unsupported:
            supported = sorted(set.intersection(*(set(metric.dimensions) for metric in metrics)))
            return Clarification(
                code="unsupported_dimension",
                message=f"指标不支持维度：{', '.join(unsupported)}。",
                options=supported,
            )

        return AnalysisIntent(
            kind=kind,
            metric_ids=metric_ids,
            dimensions=dimensions,
            current=current,
            baseline=baseline,
            filters=filters,
            change_direction=self._change_direction(question),
            sort_direction="asc" if any(word in question for word in ("最低", "最少", "倒数")) else "desc",
        )

    @staticmethod
    def _kind(question: str) -> Literal["query", "compare", "root_cause"]:
        if any(word in question for word in ROOT_CAUSE_WORDS):
            return "root_cause"
        if any(word in question for word in COMPARE_WORDS):
            return "compare"
        return "query"

    @staticmethod
    def _change_direction(question: str) -> Literal["increase", "decrease", "absolute"]:
        if any(word in question for word in DECREASE_WORDS):
            return "decrease"
        if any(word in question for word in INCREASE_WORDS):
            return "increase"
        return "absolute"

    @staticmethod
    def _contains_relative_time(question: str) -> bool:
        return any(word in question for word in ("上月", "上个月", "本月", "这个月", "近30天", "最近30天"))

    @staticmethod
    def _unsupported_dimensions(
        metrics: list[MetricDefinition], dimensions: list[str], filters: list[SemanticFilter]
    ) -> list[str]:
        requested = dimensions + [item.dimension for item in filters]
        return sorted(
            {
                dimension
                for dimension in requested
                if any(not metric.supports(dimension) for metric in metrics)
            }
        )
