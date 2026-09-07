from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

from .compiler import QueryPlan
from .errors import QueryExecutionError


@dataclass(frozen=True)
class ExecutionResult:
    rows: list[dict[str, Any]]
    elapsed_ms: float


class QueryExecutor(Protocol):
    def execute(self, plan: QueryPlan) -> ExecutionResult: ...

    def health(self) -> bool: ...


class PostgresExecutor:
    def __init__(self, dsn: str, statement_timeout_ms: int = 5000):
        if not dsn:
            raise ValueError("PostgreSQL DSN must not be empty")
        if not 100 <= statement_timeout_ms <= 30000:
            raise ValueError("statement timeout must be between 100 and 30000 ms")
        self.dsn = dsn
        self.statement_timeout_ms = statement_timeout_ms

    @staticmethod
    def _assert_read_only_sql(sql: str) -> None:
        normalized = sql.lstrip().upper()
        forbidden = re.search(
            r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|COPY|CALL|DO|GRANT|REVOKE)\b",
            normalized,
        )
        if not normalized.startswith(("SELECT ", "WITH ")) or ";" in sql or forbidden:
            raise QueryExecutionError("only one compiler-generated SELECT statement may be executed")

    def execute(self, plan: QueryPlan) -> ExecutionResult:
        self._assert_read_only_sql(plan.sql)
        started = time.perf_counter()
        try:
            with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute(f"SET LOCAL statement_timeout = '{self.statement_timeout_ms}ms'")
                rows = connection.execute(plan.sql, plan.parameters).fetchall()
        except psycopg.Error as exc:
            raise QueryExecutionError(f"PostgreSQL query failed: {exc.diag.message_primary or exc}") from exc
        return ExecutionResult(
            rows=[dict(row) for row in rows], elapsed_ms=(time.perf_counter() - started) * 1000
        )

    def health(self) -> bool:
        try:
            with psycopg.connect(self.dsn, connect_timeout=2) as connection:
                row = connection.execute("SELECT 1").fetchone()
                return bool(row and row[0] == 1)
        except psycopg.Error:
            return False
