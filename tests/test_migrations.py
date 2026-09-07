from __future__ import annotations

from pathlib import Path

import pytest

import insightflow_data.migrations as migration_module
from insightflow_data.migrations import MigrationError, SqlMigration, apply_migrations, discover_migrations


class FakeResult:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, applied=None):
        self.applied = dict(applied or {})
        self.queries = []

    def execute(self, query, params=None):
        self.queries.append((query, params))
        if query.startswith("SELECT version"):
            return FakeResult(sorted(self.applied.items()))
        if "INSERT INTO public.insightflow_schema_history" in query:
            self.applied[int(params[0])] = str(params[2])
        return FakeResult()


def write_migration(directory: Path, name: str, sql: str = "SELECT 1") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(sql, encoding="utf-8")
    return path


def test_discovers_ordered_migrations_with_stable_checksums(artifact_dir):
    write_migration(artifact_dir, "V002__add_view.sql", "SELECT 2\r\n")
    write_migration(artifact_dir, "V001__initial_schema.sql", "SELECT 1\n")

    migrations = discover_migrations(artifact_dir)

    assert [migration.version for migration in migrations] == [1, 2]
    assert migrations[0].description == "initial schema"
    assert len(migrations[0].checksum) == 64


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["V002__missing_first.sql"],
        ["V001__first.sql", "V003__gap.sql"],
        ["V001__first.sql", "V001__duplicate.sql"],
    ],
)
def test_rejects_missing_or_non_contiguous_migrations(artifact_dir, names):
    for name in names:
        write_migration(artifact_dir, name)
    with pytest.raises(MigrationError):
        discover_migrations(artifact_dir)


def test_applies_each_migration_once(monkeypatch, artifact_dir):
    path = write_migration(artifact_dir, "V001__initial.sql")
    migration = SqlMigration(1, "initial", path, "SELECT 1", "a" * 64)
    monkeypatch.setattr(migration_module, "discover_migrations", lambda: (migration,))
    connection = FakeConnection()

    assert apply_migrations(connection) == (1,)
    assert apply_migrations(connection) == ()
    assert sum(query == "SELECT 1" for query, _ in connection.queries) == 1


def test_rejects_changed_applied_migration(monkeypatch, artifact_dir):
    path = write_migration(artifact_dir, "V001__initial.sql")
    migration = SqlMigration(1, "initial", path, "SELECT 1", "a" * 64)
    monkeypatch.setattr(migration_module, "discover_migrations", lambda: (migration,))

    with pytest.raises(MigrationError, match="checksum mismatch"):
        apply_migrations(FakeConnection({1: "b" * 64}))
