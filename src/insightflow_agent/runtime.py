from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from insightflow_data.config import ROOT
from insightflow_query.catalog import SemanticCatalog

from .models import RuntimeVersions

DEFAULT_RUNTIME_CONFIG = ROOT / "config" / "agent_runtime.yaml"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_runtime_versions(
    catalog: SemanticCatalog, config_path: Path = DEFAULT_RUNTIME_CONFIG
) -> RuntimeVersions:
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    prompt_path = ROOT / config["prompt"]["path"]
    return RuntimeVersions(
        prompt_id=config["prompt"]["id"],
        prompt_version=str(config["prompt"]["version"]),
        prompt_hash=_sha256(prompt_path),
        model_id=config["model"]["id"],
        model_version=str(config["model"]["version"]),
        parser_version=str(config["components"]["parser"]),
        planner_version=str(config["components"]["planner"]),
        answer_version=str(config["components"]["answer"]),
        catalog_version=str(catalog.raw["version"]),
        catalog_hash=catalog.hash,
        intent_provider_id="rules",
    )
