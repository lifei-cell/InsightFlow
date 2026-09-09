from __future__ import annotations

import os

import psycopg
import pytest

from insightflow_data.artifacts import write_bundle
from insightflow_data.db import load_postgres, validate_postgres


@pytest.mark.skipif(not os.getenv("INSIGHTFLOW_TEST_DSN"), reason="INSIGHTFLOW_TEST_DSN is not configured")
def test_postgres_load_and_all_analysis_queries(artifact_dir, ci_profile, ci_bundle):
    dsn = os.environ["INSIGHTFLOW_TEST_DSN"]
    write_bundle(ci_bundle, ci_profile, artifact_dir)
    load_postgres(artifact_dir, dsn)
    assert validate_postgres(artifact_dir, dsn) == []

    with psycopg.connect(dsn) as connection:
        migrations = connection.execute(
            "SELECT version, description FROM public.insightflow_schema_history ORDER BY version"
        ).fetchall()
    assert migrations == [
        (1, "initial schema"),
        (2, "agent sessions runs feedback"),
        (3, "secure agent sessions"),
        (4, "asynchronous analysis jobs"),
        (5, "analysis workspace"),
        (6, "analysis job leases"),
    ]
