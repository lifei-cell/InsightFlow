from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import polars as pl

from . import __version__
from .config import DataProfile
from .constants import MONEY_COLUMNS, TABLE_ORDER
from .generator import DataBundle

PRIMARY_KEYS = {
    "users": ("user_id",),
    "products": ("product_id",),
    "orders": ("order_id",),
    "order_items": ("order_item_id",),
    "refunds": ("refund_id",),
    "marketing_daily": ("metric_date", "region", "channel", "campaign_id"),
    "traffic_daily": ("metric_date", "region", "channel", "device"),
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _public_frame(table: str, frame: pl.DataFrame) -> pl.DataFrame:
    expressions: list[pl.Expr] = []
    for column in MONEY_COLUMNS.get(table, ()):
        cents = f"{column}_cents"
        expressions.append((pl.col(cents).cast(pl.Decimal(18, 2)) / 100).alias(column))
    if expressions:
        frame = frame.with_columns(expressions).drop([f"{name}_cents" for name in MONEY_COLUMNS[table]])
    return frame


def _profile_hash(profile: DataProfile) -> str:
    payload = json.dumps(asdict(profile), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def write_bundle(
    bundle: DataBundle,
    profile: DataProfile,
    output_dir: Path,
    formats: tuple[str, ...] = ("csv", "parquet"),
) -> dict[str, object]:
    unknown = set(formats) - {"csv", "parquet"}
    if unknown:
        raise ValueError(f"Unsupported formats: {sorted(unknown)}")
    output_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, object]] = {}
    for table in TABLE_ORDER:
        frame = _public_frame(table, bundle.tables[table])
        for file_format in formats:
            directory = output_dir / file_format
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{table}.{file_format}"
            if file_format == "csv":
                frame.write_csv(path, datetime_format="%Y-%m-%dT%H:%M:%S%z")
            else:
                frame.write_parquet(path, compression="zstd", statistics=True)
            relative = path.relative_to(output_dir).as_posix()
            files[relative] = {
                "table": table,
                "format": file_format,
                "rows": frame.height,
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }

    private_dir = output_dir / "ground_truth"
    private_dir.mkdir(parents=True, exist_ok=True)
    ground_truth = cast(dict[str, Any], dict(bundle.ground_truth))
    ground_truth["profile_hash"] = _profile_hash(profile)
    ground_truth_path = private_dir / "ground_truth.json"
    ground_truth_path.write_text(
        json.dumps(ground_truth, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    answers_path = private_dir / "expected_answers.md"
    month = ground_truth["monthly_metrics"]
    answers_path.write_text(
        "# 标准业务答案\n\n"
        "> 本文件仅用于测试与评测，不装载到分析数据库。\n\n"
        f"1. 2026 年 8 月 GMV：`{month['2026-08']['gmv']}` 元。\n"
        f"2. 2026 年 7 月 Gross Profit：`{month['2026-07']['gross_profit']}` 元；"
        f"8 月：`{month['2026-08']['gross_profit']}` 元。\n"
        f"3. 利润下降最大的 Region：`{ground_truth['rankings']['region'][0]['value']}`。\n"
        f"4. 贡献最大的 Category：`{ground_truth['rankings']['category'][0]['value']}`。\n"
        f"5. 最大影响渠道：`{ground_truth['rankings']['channel'][0]['value']}`。\n"
        f"6. 驱动贡献：`{json.dumps(ground_truth['driver_contributions'], ensure_ascii=False)}`。\n"
        f"7. 根因链：`{' → '.join(ground_truth['root_cause']['path'])}`。\n",
        encoding="utf-8",
    )

    manifest = {
        "schema_version": 1,
        "generator_version": __version__,
        "profile": profile.name,
        "profile_hash": _profile_hash(profile),
        "seed": profile.seed,
        "period": {"start": profile.start_date.isoformat(), "end": profile.end_date.isoformat()},
        "timezone": profile.timezone,
        "tables": {name: bundle.tables[name].height for name in TABLE_ORDER},
        "files": dict(sorted(files.items())),
        "ground_truth": {
            "path": ground_truth_path.relative_to(output_dir).as_posix(),
            "sha256": _sha256(ground_truth_path),
        },
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def validate_artifacts(output_dir: Path) -> list[str]:
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    errors: list[str] = []
    for relative, metadata in manifest["files"].items():
        path = output_dir / relative
        if not path.exists():
            errors.append(f"missing file: {relative}")
            continue
        if _sha256(path) != metadata["sha256"]:
            errors.append(f"checksum mismatch: {relative}")
        frame = pl.read_csv(path) if metadata["format"] == "csv" else pl.read_parquet(path)
        if frame.height != metadata["rows"]:
            errors.append(f"row count mismatch: {relative}")
    for table in TABLE_ORDER:
        csv_path = output_dir / "csv" / f"{table}.csv"
        parquet_path = output_dir / "parquet" / f"{table}.parquet"
        if csv_path.exists() and parquet_path.exists():
            money_overrides = {name: pl.Decimal(18, 2) for name in MONEY_COLUMNS.get(table, ())}
            csv = pl.read_csv(csv_path, schema_overrides=money_overrides)
            parquet = pl.read_parquet(parquet_path)
            keys = list(PRIMARY_KEYS[table])
            if (
                csv.select(keys)
                .sort(keys)
                .cast(pl.String)
                .equals(parquet.select(keys).sort(keys).cast(pl.String))
                is False
            ):
                errors.append(f"primary key mismatch between CSV and Parquet: {table}")
            for column in MONEY_COLUMNS.get(table, ()):
                if csv[column].sum() != parquet[column].sum():
                    errors.append(f"money total mismatch between CSV and Parquet: {table}.{column}")
    return errors
