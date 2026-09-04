from __future__ import annotations

import json

from insightflow_data.artifacts import validate_artifacts, write_bundle
from insightflow_data.constants import TABLE_ORDER


def test_csv_and_parquet_artifacts_are_consistent(artifact_dir, ci_profile, ci_bundle):
    manifest = write_bundle(ci_bundle, ci_profile, artifact_dir)
    assert manifest["tables"]["orders"] == 10000
    assert len(manifest["files"]) == len(TABLE_ORDER) * 2
    assert validate_artifacts(artifact_dir) == []


def test_artifact_checksums_are_reproducible(artifact_dir, ci_profile, ci_bundle):
    first_dir = artifact_dir / "first"
    second_dir = artifact_dir / "second"
    first = write_bundle(ci_bundle, ci_profile, first_dir)
    second = write_bundle(ci_bundle, ci_profile, second_dir)
    assert {
        name: value["sha256"] for name, value in first["files"].items()
    } == {
        name: value["sha256"] for name, value in second["files"].items()
    }
    truth = json.loads((first_dir / "ground_truth" / "ground_truth.json").read_text(encoding="utf-8"))
    assert truth["profile_hash"] == first["profile_hash"]
