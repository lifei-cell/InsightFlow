from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import ROOT

MIGRATIONS_DIR = ROOT / "sql" / "migrations"


class MigrationError(RuntimeError):
    """Raised when migration discovery or integrity validation fails."""


class MigrationConnection(Protocol):
    def execute(self, query: str, params: tuple[object, ...] | None = None): ...


@dataclass(frozen=True)
class SqlMigration:
    version: int
    description: str
    path: Path
    sql: str
    checksum: str


def _checksum(sql: str) -> str:
    normalized = sql.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> tuple[SqlMigration, ...]:
    migrations: list[SqlMigration] = []
    pattern = re.compile(r"^V(?P<version>0*[1-9]\d*)__(?P<description>.+)\.sql$")
    for path in sorted(directory.glob("V*__*.sql")):
        match = pattern.fullmatch(path.name)
        if match is None:
            raise MigrationError(f"invalid migration filename: {path.name}")
        sql = path.read_text(encoding="utf-8")
        migrations.append(
            SqlMigration(
                version=int(match.group("version")),
                description=match.group("description").replace("_", " "),
                path=path,
                sql=sql,
                checksum=_checksum(sql),
            )
        )
    migrations.sort(key=lambda migration: migration.version)
    if not migrations:
        raise MigrationError(f"no SQL migrations found in {directory}")
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise MigrationError(f"duplicate migration versions: {versions}")
    expected = list(range(1, versions[-1] + 1))
    if versions != expected:
        raise MigrationError(f"migration versions must be contiguous: expected {expected}, got {versions}")
    return tuple(migrations)


def apply_migrations(connection: MigrationConnection) -> tuple[int, ...]:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS public.insightflow_schema_history (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            checksum CHAR(64) NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    applied = {
        int(row[0]): str(row[1]).strip()
        for row in connection.execute(
            "SELECT version, checksum FROM public.insightflow_schema_history ORDER BY version"
        ).fetchall()
    }
    applied_now: list[int] = []
    for migration in discover_migrations():
        existing_checksum = applied.get(migration.version)
        if existing_checksum is not None:
            if existing_checksum != migration.checksum:
                raise MigrationError(
                    f"checksum mismatch for migration V{migration.version:03d}: {migration.path.name}"
                )
            continue
        connection.execute(migration.sql)
        connection.execute(
            """
            INSERT INTO public.insightflow_schema_history(version, description, checksum)
            VALUES (%s, %s, %s)
            """,
            (migration.version, migration.description, migration.checksum),
        )
        applied_now.append(migration.version)
    return tuple(applied_now)
