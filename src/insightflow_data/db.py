from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from .artifacts import PRIMARY_KEYS
from .config import ROOT
from .constants import TABLE_ORDER
from .migrations import apply_migrations


def _fetchone(
    connection: psycopg.Connection, query: str, params: tuple[object, ...] | None = None
) -> tuple[Any, ...]:
    row = connection.execute(query, params).fetchone()
    if row is None:
        raise RuntimeError("PostgreSQL query unexpectedly returned no row")
    return row


def load_postgres(output_dir: Path, dsn: str) -> None:
    with psycopg.connect(dsn) as connection:
        apply_migrations(connection)
        for table in reversed(TABLE_ORDER):
            connection.execute(f'TRUNCATE TABLE "{table}" CASCADE')
        for table in TABLE_ORDER:
            path = output_dir / "csv" / f"{table}.csv"
            if not path.exists():
                raise FileNotFoundError(f"CSV artifact is required for loading: {path}")
            with path.open("r", encoding="utf-8", newline="") as source:
                header = source.readline().strip()
                columns = ", ".join(f'"{name}"' for name in header.split(","))
                with connection.cursor().copy(
                    f'COPY "{table}" ({columns}) FROM STDIN WITH (FORMAT CSV, HEADER FALSE)'
                ) as copy:
                    while chunk := source.read(1024 * 1024):
                        copy.write(chunk)


def migrate_postgres(dsn: str) -> tuple[int, ...]:
    with psycopg.connect(dsn) as connection:
        return apply_migrations(connection)


def validate_postgres(output_dir: Path, dsn: str) -> list[str]:
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    ground_truth = json.loads((output_dir / manifest["ground_truth"]["path"]).read_text(encoding="utf-8"))
    errors: list[str] = []
    with psycopg.connect(dsn) as connection:
        for table in TABLE_ORDER:
            actual = _fetchone(connection, f'SELECT COUNT(*) FROM "{table}"')[0]
            expected = manifest["tables"][table]
            if actual != expected:
                errors.append(f"{table}: expected {expected} rows, got {actual}")
            key = ", ".join(f'"{value}"' for value in PRIMARY_KEYS[table])
            duplicates = _fetchone(
                connection,
                f'SELECT COUNT(*) FROM (SELECT {key} FROM "{table}" GROUP BY {key} HAVING COUNT(*) > 1) d',
            )[0]
            if duplicates:
                errors.append(f"{table}: {duplicates} duplicate primary keys")
        orphan_checks = {
            "orders.user_id": (
                "SELECT COUNT(*) FROM orders o LEFT JOIN users u USING(user_id) WHERE u.user_id IS NULL"
            ),
            "order_items.order_id": (
                "SELECT COUNT(*) FROM order_items i LEFT JOIN orders o USING(order_id) "
                "WHERE o.order_id IS NULL"
            ),
            "order_items.product_id": (
                "SELECT COUNT(*) FROM order_items i LEFT JOIN products p USING(product_id) "
                "WHERE p.product_id IS NULL"
            ),
            "refunds.order_item_id": (
                "SELECT COUNT(*) FROM refunds r LEFT JOIN order_items i USING(order_item_id) "
                "WHERE i.order_item_id IS NULL"
            ),
        }
        for name, query in orphan_checks.items():
            if count := _fetchone(connection, query)[0]:
                errors.append(f"{name}: {count} orphan rows")
        for month in ("2026-07", "2026-08"):
            actual = _fetchone(
                connection,
                """
                SELECT SUM(gmv), SUM(gross_profit)
                FROM analytics.order_item_metrics
                WHERE to_char(metric_date, 'YYYY-MM') = %s
                """,
                (month,),
            )
            expected = ground_truth["monthly_metrics"][month]
            if actual[0] != Decimal(expected["gmv"]):
                errors.append(f"{month} GMV: expected {expected['gmv']}, got {actual[0]}")
            if actual[1] != Decimal(expected["gross_profit"]):
                errors.append(f"{month} gross profit: expected {expected['gross_profit']}, got {actual[1]}")
        for dimension in ("region", "category", "channel"):
            actual = _fetchone(
                connection,
                f"""
                SELECT {dimension}
                FROM analytics.order_item_metrics
                GROUP BY {dimension}
                ORDER BY
                  SUM(gross_profit) FILTER (WHERE metric_date BETWEEN DATE '2026-07-01' AND DATE '2026-07-31')
                  - SUM(gross_profit) FILTER (
                      WHERE metric_date BETWEEN DATE '2026-08-01' AND DATE '2026-08-31'
                    ) DESC
                LIMIT 1
                """,
            )[0]
            expected = ground_truth["rankings"][dimension][0]["value"]
            if actual != expected:
                errors.append(f"root cause {dimension}: expected {expected}, got {actual}")
        query_dir = ROOT / "sql" / "analysis"
        for query_path in sorted(query_dir.glob("*.sql")):
            try:
                connection.execute(query_path.read_text(encoding="utf-8")).fetchall()
            except Exception as exc:  # surfaced with the failing asset name
                errors.append(f"analysis query {query_path.name} failed: {exc}")
                connection.rollback()
    return errors
