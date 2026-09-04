from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "data_profiles.yaml"


@dataclass(frozen=True)
class DataProfile:
    name: str
    seed: int
    start_date: date
    end_date: date
    timezone: str
    anomaly_month: str
    users: int
    products: int
    orders: int


def load_profile(name: str, config_path: Path = DEFAULT_CONFIG) -> DataProfile:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if name not in raw["profiles"]:
        choices = ", ".join(sorted(raw["profiles"]))
        raise ValueError(f"Unknown profile {name!r}; expected one of: {choices}")
    common = raw["common"]
    profile = raw["profiles"][name]
    return DataProfile(
        name=name,
        seed=int(common["seed"]),
        start_date=date.fromisoformat(common["start_date"]),
        end_date=date.fromisoformat(common["end_date"]),
        timezone=str(common["timezone"]),
        anomaly_month=str(common["anomaly_month"]),
        users=int(profile["users"]),
        products=int(profile["products"]),
        orders=int(profile["orders"]),
    )
