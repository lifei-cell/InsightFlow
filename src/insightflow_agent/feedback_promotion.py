from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import psycopg
import yaml
from psycopg.rows import dict_row


class FeedbackPromotionError(ValueError):
    pass


@dataclass(frozen=True)
class FeedbackSampleRow:
    feedback_id: UUID
    question: str
    correction: dict[str, Any]
    created_at: datetime


class FeedbackSampleSource(Protocol):
    def candidates(self, tenant_id: UUID, limit: int) -> list[FeedbackSampleRow]: ...


class PostgresFeedbackSampleSource:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def candidates(self, tenant_id: UUID, limit: int) -> list[FeedbackSampleRow]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT f.feedback_id, r.question, f.correction_json, f.created_at
                FROM agent.feedback AS f
                JOIN agent.analysis_runs AS r
                  ON r.analysis_id = f.analysis_id
                 AND r.tenant_id = f.tenant_id
                 AND r.user_id = f.user_id
                WHERE f.tenant_id = %s
                  AND f.rating = -1
                  AND f.expires_at > CURRENT_TIMESTAMP
                  AND f.correction_json ? 'evaluation_case'
                ORDER BY f.created_at DESC, f.feedback_id DESC
                LIMIT %s
                """,
                (tenant_id, limit),
            ).fetchall()
        return [
            FeedbackSampleRow(
                feedback_id=row["feedback_id"],
                question=row["question"],
                correction=row["correction_json"],
                created_at=row["created_at"],
            )
            for row in rows
        ]


def build_feedback_suite(rows: list[FeedbackSampleRow]) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    seen_questions: set[str] = set()
    rejected = 0
    for row in rows:
        question_key = row.question.strip().casefold()
        raw_case = row.correction.get("evaluation_case")
        if question_key in seen_questions or not isinstance(raw_case, dict):
            rejected += 1
            continue
        try:
            case = _validated_case(row, raw_case)
        except FeedbackPromotionError:
            rejected += 1
            continue
        seen_questions.add(question_key)
        cases.append(case)
    if not cases:
        raise FeedbackPromotionError("no valid corrected feedback samples were found")
    return {
        "version": 1,
        "visibility": "private",
        "description": "由负向反馈中的结构化人工修正生成；问题文本已沿用入库脱敏结果。",
        "source": {
            "kind": "agent_feedback",
            "selected": len(cases),
            "rejected": rejected,
        },
        "cases": cases,
    }


def promote_feedback(
    source: FeedbackSampleSource,
    tenant_id: UUID,
    output: Path,
    *,
    limit: int = 1000,
    replace: bool = False,
) -> dict[str, Any]:
    if limit < 1 or limit > 10_000:
        raise FeedbackPromotionError("limit must be between 1 and 10000")
    if output.exists() and not replace:
        raise FeedbackPromotionError(f"output already exists: {output}; use --replace explicitly")
    suite = build_feedback_suite(source.candidates(tenant_id, limit))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        yaml.safe_dump(suite, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return {
        "output": str(output),
        "selected": suite["source"]["selected"],
        "rejected": suite["source"]["rejected"],
    }


def _validated_case(row: FeedbackSampleRow, raw: dict[str, Any]) -> dict[str, Any]:
    expected = raw.get("expected")
    if not isinstance(expected, dict) or expected.get("status") not in {
        "completed",
        "needs_clarification",
    }:
        raise FeedbackPromotionError("evaluation_case.expected.status is invalid")
    if expected["status"] == "completed":
        intent = expected.get("intent")
        if not isinstance(intent, dict) or intent.get("kind") not in {
            "query",
            "compare",
            "root_cause",
        }:
            raise FeedbackPromotionError("completed evaluation case requires an intent kind")
    elif expected.get("clarification_code") not in {
        "metric_missing",
        "metric_ambiguous",
        "time_missing",
        "time_ambiguous",
        "unsupported_dimension",
    }:
        raise FeedbackPromotionError("clarification evaluation case requires a valid code")
    facts = raw.get("expected_facts", [])
    if not isinstance(facts, list) or any(
        not isinstance(fact, dict) or not {"metric_id", "source_field", "value"} <= set(fact)
        for fact in facts
    ):
        raise FeedbackPromotionError("expected_facts has an invalid contract")
    tags = raw.get("tags", ["feedback"])
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
        raise FeedbackPromotionError("tags must be non-empty strings")
    case: dict[str, Any] = {
        "id": f"FB-{str(row.feedback_id).upper()}",
        "question": row.question.strip(),
        "tags": sorted(set(tags) | {"feedback"}),
        "expected": expected,
    }
    if raw.get("as_of") is not None:
        case["as_of"] = raw["as_of"]
    if facts:
        case["expected_facts"] = facts
    return case
