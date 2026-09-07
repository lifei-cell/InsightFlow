from pathlib import Path

import pytest

from insightflow_agent.evaluation import DEFAULT_PUBLIC_CASES, EvaluationSuiteError, load_suite


def test_public_suite_has_explicit_visibility_and_quality_sample():
    suite = load_suite(DEFAULT_PUBLIC_CASES, "public")

    assert suite.visibility == "public"
    assert len(suite.cases) == 24
    assert len(suite.sha256) == 64
    assert sum(len(case.get("expected_facts", [])) for case in suite.cases) == 8


def test_suite_visibility_cannot_be_mixed(artifact_dir: Path):
    path = artifact_dir / "hidden.yaml"
    path.write_text(
        "version: 1\nvisibility: public\ncases:\n  - id: X01\n    question: test\n",
        encoding="utf-8",
    )

    with pytest.raises(EvaluationSuiteError, match="visibility=private"):
        load_suite(path, "private")
