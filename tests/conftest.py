from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from insightflow_data.config import load_profile
from insightflow_data.generator import generate


@pytest.fixture(scope="session")
def ci_profile():
    return load_profile("ci")


@pytest.fixture(scope="session")
def ci_bundle(ci_profile):
    return generate(ci_profile)


@pytest.fixture
def artifact_dir(request):
    path = Path("build") / "test-artifacts" / request.node.name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)
