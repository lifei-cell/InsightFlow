from __future__ import annotations

import time
import uuid
from typing import Protocol

from insightflow_query.models import (
    AnalysisRequest,
    CompareRequest,
    DrillDownRequest,
    QueryResponse,
    SemanticFilter,
)

from .answer import GroundedAnswerBuilder
from .execution import AnalysisExecutionControl
from .intent_resolver import HybridIntentResolver, IntentResolver
from .models import (
    AgentRequest,
    AgentResponse,
    AnalysisStep,
    Clarification,
    ConversationContext,
    EvidenceReference,
    ExecutedStep,
    FilterBinding,
)
from .parser import NaturalLanguageIntentParser
from .planner import ControlledAnalysisPlanner
from .privacy import mask_text
from .runtime import load_runtime_versions
from .security import INTERNAL_PRINCIPAL, AuthPrincipal
from .store import AgentRunStore
from .store_memory import InMemoryAgentRunStore


class SemanticQueryPort(Protocol):
    def query(self, request: AnalysisRequest) -> QueryResponse: ...

    def compare(self, request: CompareRequest) -> QueryResponse: ...

    def drill_down(self, request: DrillDownRequest) -> QueryResponse: ...


class ControlledAgentService:
    def __init__(
        self,
        parser: NaturalLanguageIntentParser,
        planner: ControlledAnalysisPlanner,
        query: SemanticQueryPort,
        store: AgentRunStore | None = None,
        intent_resolver: IntentResolver | None = None,
    ):
        self.parser = parser
        self.planner = planner
        self.query_service = query
        self.answer_builder = GroundedAnswerBuilder(parser.catalog)
        self.store = store or InMemoryAgentRunStore()
        self.intent_resolver = intent_resolver or HybridIntentResolver(parser)
        self.versions = load_runtime_versions(parser.catalog)

    def analyze(
        self,
        request: AgentRequest,
        principal: AuthPrincipal = INTERNAL_PRINCIPAL,
        execution_control: AnalysisExecutionControl | None = None,
        source_job_id: uuid.UUID | None = None,
    ) -> AgentResponse:
        started = time.perf_counter()
        analysis_id = str(uuid.uuid4())
        session_id = request.session_id or uuid.uuid4()
        safe_request = request.model_copy(
            update={"question": mask_text(request.question), "session_id": session_id}
        )
        if request.session_id is not None:
            self.store.assert_session_access(session_id, principal)
        previous = self.store.latest_completed(session_id, principal)
        previous_intent = previous.response.intent if previous is not None else None
        direct = self.intent_resolver.resolve(safe_request)
        resolved = (
            self.intent_resolver.resolve(safe_request, previous_intent)
            if previous_intent is not None and isinstance(direct.value, Clarification)
            else direct
        )
        if execution_control is not None:
            execution_control.checkpoint()
        parsed = resolved.value
        inherited = isinstance(direct.value, Clarification) and not isinstance(parsed, Clarification)
        versions = self.versions.model_copy(
            update={
                "model_id": resolved.resolution.model_id,
                "model_version": resolved.resolution.model_version,
                "intent_provider_id": (
                    resolved.resolution.requested_provider_id
                    if resolved.resolution.selected_provider_id == "llm"
                    else "rules"
                ),
            }
        )
        context = ConversationContext(
            source_analysis_ids=[previous.analysis_id] if inherited and previous is not None else [],
            inherited=inherited,
        )
        if isinstance(parsed, Clarification):
            response = AgentResponse(
                analysis_id=analysis_id,
                session_id=session_id,
                duration_ms=(time.perf_counter() - started) * 1000,
                status="needs_clarification",
                question=safe_request.question,
                clarification=parsed,
                context=context,
                intent_resolution=resolved.resolution,
                versions=versions,
            )
            if execution_control is not None:
                execution_control.checkpoint()
            return self.store.record(response, principal, source_job_id).response
        plan = self.planner.create_plan(parsed)
        if execution_control is not None:
            execution_control.register_plan(plan.steps)
        traces = self._execute(plan.steps, execution_control)
        evidence = self._evidence(traces)
        answer = self.answer_builder.build(parsed, traces, evidence)
        response = AgentResponse(
            analysis_id=analysis_id,
            session_id=session_id,
            duration_ms=(time.perf_counter() - started) * 1000,
            status="completed",
            question=safe_request.question,
            intent=parsed,
            plan=plan,
            answer=answer,
            context=context,
            intent_resolution=resolved.resolution,
            versions=versions,
            traces=traces,
            evidence=evidence,
        )
        if execution_control is not None:
            execution_control.checkpoint()
        return self.store.record(response, principal, source_job_id).response

    def _execute(
        self,
        steps: list[AnalysisStep],
        execution_control: AnalysisExecutionControl | None = None,
    ) -> list[ExecutedStep]:
        traces: list[ExecutedStep] = []
        traces_by_id: dict[str, ExecutedStep] = {}
        for step in steps:
            step_started = execution_control.before_step(step) if execution_control else None
            try:
                if step.operation == "query":
                    query_request = AnalysisRequest(
                        metrics=step.metrics,
                        dimensions=step.dimensions,
                        time_range=step.time_range,
                        filters=step.filters,
                        order_by=step.order_by,
                        limit=step.limit,
                    )
                    response = self.query_service.query(query_request)
                    resolved_request = query_request.model_dump(mode="json")
                elif step.operation == "compare":
                    resolved_filters = self._resolve_filters(
                        step.filters, step.filter_bindings, traces_by_id
                    )
                    if resolved_filters is None:
                        if execution_control is not None:
                            execution_control.skip_step(step, "filter_binding_unavailable")
                        break
                    compare_request = CompareRequest(
                        metric=step.metric,
                        dimensions=step.dimensions,
                        current=step.current,
                        baseline=step.baseline,
                        filters=resolved_filters,
                        order_by=step.order_by,
                        limit=step.limit,
                    )
                    response = self.query_service.compare(compare_request)
                    resolved_request = compare_request.model_dump(mode="json")
                else:
                    resolved_filters = self._resolve_filters(
                        step.filters, step.filter_bindings, traces_by_id
                    )
                    if resolved_filters is None:
                        if execution_control is not None:
                            execution_control.skip_step(step, "filter_binding_unavailable")
                        break
                    drill_request = DrillDownRequest(
                        metric=step.metric,
                        dimension=step.dimension,
                        current=step.current,
                        baseline=step.baseline,
                        filters=resolved_filters,
                        order_by=step.order_by,
                        limit=step.limit,
                    )
                    response = self.query_service.drill_down(drill_request)
                    resolved_request = drill_request.model_dump(mode="json")
            except Exception:
                if execution_control is not None and step_started is not None:
                    execution_control.failed_step(step, step_started)
                raise
            trace = ExecutedStep(
                step_id=step.step_id,
                operation=step.operation,
                resolved_request=resolved_request,
                response=response,
            )
            traces.append(trace)
            traces_by_id[step.step_id] = trace
            if execution_control is not None and step_started is not None:
                execution_control.after_step(step, step_started)
        return traces

    @staticmethod
    def _resolve_filters(
        filters: list[SemanticFilter],
        bindings: list[FilterBinding],
        traces_by_id: dict[str, ExecutedStep],
    ) -> list[SemanticFilter] | None:
        resolved = list(filters)
        for binding in bindings:
            source = traces_by_id.get(binding.source_step_id)
            if source is None or len(source.response.data) <= binding.row_index:
                return None
            value = source.response.data[binding.row_index].get(binding.source_field)
            if not isinstance(value, (str, int, float)) or isinstance(value, bool):
                return None
            resolved.append(SemanticFilter(dimension=binding.dimension, value=value))
        return resolved

    @staticmethod
    def _evidence(traces: list[ExecutedStep]) -> list[EvidenceReference]:
        return [
            EvidenceReference(
                evidence_id=f"evidence_{index}",
                step_id=trace.step_id,
                query_id=trace.response.query_id,
                evidence_hash=trace.response.evidence.evidence_hash,
                catalog_hash=trace.response.evidence.catalog_hash,
                metric_ids=[metric.id for metric in trace.response.metric_context],
                row_count=trace.response.evidence.row_count,
            )
            for index, trace in enumerate(traces, start=1)
        ]
