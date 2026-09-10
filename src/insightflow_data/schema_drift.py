from __future__ import annotations

from typing import Any

import psycopg


def inspect_schema_drift(dsn: str, datasets: dict[str, Any]) -> dict[str, Any]:
    reports: list[dict[str, Any]] = []
    with psycopg.connect(dsn) as connection:
        for dataset_id, dataset in sorted(datasets.items()):
            schema_name, relation_name = _relation_parts(str(dataset["relation"]))
            rows = connection.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = %s
                ORDER BY ordinal_position
                """,
                (schema_name, relation_name),
            ).fetchall()
            actual = {str(row[0]): str(row[1]) for row in rows}
            expected = {str(key): str(value) for key, value in dataset.get("schema", {}).items()}
            missing = sorted(set(expected) - set(actual))
            unexpected = sorted(set(actual) - set(expected))
            type_mismatches = [
                {"column": column, "expected": expected[column], "actual": actual[column]}
                for column in sorted(set(expected) & set(actual))
                if _normalized_type(expected[column]) != _normalized_type(actual[column])
            ]
            reports.append(
                {
                    "dataset": dataset_id,
                    "relation": dataset["relation"],
                    "status": (
                        "drift" if missing or unexpected or type_mismatches else "passed"
                    ),
                    "missing_columns": missing,
                    "unexpected_columns": unexpected,
                    "type_mismatches": type_mismatches,
                }
            )
    return {
        "status": "drift" if any(item["status"] == "drift" for item in reports) else "passed",
        "datasets": reports,
    }


def _relation_parts(relation: str) -> tuple[str, str]:
    if "." in relation:
        schema, name = relation.split(".", 1)
        return schema, name
    return "public", relation


def _normalized_type(value: str) -> str:
    aliases = {
        "varchar": "character varying",
        "timestamptz": "timestamp with time zone",
        "int4": "integer",
        "int8": "bigint",
        "decimal": "numeric",
    }
    normalized = " ".join(value.strip().casefold().split())
    return aliases.get(normalized, normalized)
