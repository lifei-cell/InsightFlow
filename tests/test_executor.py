from __future__ import annotations

from decimal import Decimal

import psycopg
import pytest

import insightflow_query.executor as executor_module
from insightflow_query.compiler import QueryPlan
from insightflow_query.errors import QueryExecutionError
from insightflow_query.executor import PostgresExecutor


class FakeCursor:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


class FakeConnection:
    def __init__(self):
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        self.queries.append((sql, params))
        if sql == "SELECT 1":
            return FakeCursor([(1,)])
        if sql.startswith("SELECT SUM"):
            return FakeCursor([{"gmv": Decimal("123.45")}])
        return FakeCursor()


def test_executor_runs_readonly_query(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(executor_module.psycopg, "connect", lambda *args, **kwargs: connection)
    plan = QueryPlan("query", "SELECT SUM(gmv) AS gmv FROM metrics", (), ("gmv",), "metrics", ("gmv",))

    result = PostgresExecutor("postgresql://test", 250).execute(plan)

    assert result.rows == [{"gmv": Decimal("123.45")}]
    assert connection.queries[0][0] == "SET TRANSACTION READ ONLY"
    assert "250ms" in connection.queries[1][0]


def test_health_returns_false_for_database_errors(monkeypatch):
    def fail(*args, **kwargs):
        raise psycopg.OperationalError("unavailable")

    monkeypatch.setattr(executor_module.psycopg, "connect", fail)
    assert PostgresExecutor("postgresql://test").health() is False


@pytest.mark.parametrize("timeout", [99, 30001])
def test_executor_rejects_invalid_timeouts(timeout):
    with pytest.raises(ValueError, match="statement timeout"):
        PostgresExecutor("postgresql://test", timeout)


def test_executor_wraps_postgres_errors(monkeypatch):
    class BrokenConnection(FakeConnection):
        def execute(self, sql, params=None):
            if sql.startswith("SELECT"):
                raise psycopg.OperationalError("query failed")
            return super().execute(sql, params)

    monkeypatch.setattr(executor_module.psycopg, "connect", lambda *args, **kwargs: BrokenConnection())
    plan = QueryPlan("query", "SELECT value FROM metrics", (), ("gmv",), "metrics", ("gmv",))

    with pytest.raises(QueryExecutionError, match="PostgreSQL query failed"):
        PostgresExecutor("postgresql://test").execute(plan)
