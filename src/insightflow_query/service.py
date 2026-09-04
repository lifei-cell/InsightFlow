from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime

from .catalog import SemanticCatalog
from .compiler import QueryPlan, SemanticSqlCompiler
from .executor import QueryExecutor
from .models import AnalysisRequest, CompareRequest, DrillDownRequest, Evidence, QueryResponse


LOGGER = logging.getLogger("insightflow.semantic_query")


class SemanticQueryService:
    def __init__(self, catalog: SemanticCatalog, executor: QueryExecutor):
        self.catalog = catalog
        self.executor = executor
        self.compiler = SemanticSqlCompiler(catalog)

    def _execute(self, plan: QueryPlan) -> QueryResponse:
        result = self.executor.execute(plan)
        query_id = str(uuid.uuid4())
        evidence_payload = {
            "catalog_hash": self.catalog.hash,
            "sql": plan.sql,
            "parameters": plan.parameters,
            "rows": result.rows,
        }
        evidence_hash = hashlib.sha256(
            json.dumps(evidence_payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        response = QueryResponse(
            query_id=query_id,
            kind=plan.kind,
            generated_at=datetime.now(UTC),
            data=result.rows,
            metric_context=[self.catalog.context(metric_id) for metric_id in plan.metric_ids],
            evidence=Evidence(
                catalog_hash=self.catalog.hash,
                sql=plan.sql,
                parameters=list(plan.parameters),
                source_relation=plan.source_relation,
                row_count=len(result.rows),
                elapsed_ms=round(result.elapsed_ms, 3),
                evidence_hash=evidence_hash,
            ),
        )
        LOGGER.info(
            "semantic_query_completed %s",
            json.dumps(
                {
                    "query_id": query_id,
                    "kind": plan.kind,
                    "metrics": plan.metric_ids,
                    "source_relation": plan.source_relation,
                    "row_count": len(result.rows),
                    "elapsed_ms": round(result.elapsed_ms, 3),
                    "catalog_hash": self.catalog.hash,
                    "evidence_hash": evidence_hash,
                },
                ensure_ascii=False,
            ),
        )
        return response

    def query(self, request: AnalysisRequest) -> QueryResponse:
        return self._execute(self.compiler.compile_query(request))

    def compare(self, request: CompareRequest) -> QueryResponse:
        return self._execute(self.compiler.compile_compare(request))

    def drill_down(self, request: DrillDownRequest) -> QueryResponse:
        return self._execute(self.compiler.compile_drill_down(request))
