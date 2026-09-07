from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
import tracemalloc
from pathlib import Path

from .artifacts import validate_artifacts, write_bundle
from .catalog import DEFAULT_DOCUMENT, write_metric_document
from .config import load_profile
from .db import load_postgres, migrate_postgres, validate_postgres
from .generator import generate


def _peak_rss_bytes() -> int | None:
    if os.name == "nt":

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        query = ctypes.windll.psapi.GetProcessMemoryInfo
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessMemoryCounters), ctypes.c_ulong]
        query.restype = ctypes.c_int
        handle = ctypes.c_void_p(-1)
        if query(handle, ctypes.byref(counters), counters.cb):
            return int(counters.PeakWorkingSetSize)
        return None
    import resource

    usage = resource.getrusage(resource.RUSAGE_SELF)  # type: ignore[attr-defined]
    multiplier = 1024 if sys.platform != "darwin" else 1
    return int(usage.ru_maxrss * multiplier)


def _default_output(profile: str) -> Path:
    return Path("data") / "generated" / profile


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="insightflow-data")
    commands = parser.add_subparsers(dest="command", required=True)
    generate_command = commands.add_parser("generate", help="generate deterministic ecommerce data")
    generate_command.add_argument("--profile", choices=("ci", "full"), required=True)
    generate_command.add_argument("--format", default="csv,parquet", help="comma-separated: csv,parquet")
    generate_command.add_argument("--output", type=Path)

    load_command = commands.add_parser("load", help="load CSV artifacts into PostgreSQL")
    load_command.add_argument("--profile", choices=("ci", "full"), required=True)
    load_command.add_argument("--output", type=Path)
    load_command.add_argument("--dsn", required=True)

    validate_command = commands.add_parser("validate", help="validate artifacts and optionally PostgreSQL")
    validate_command.add_argument("--profile", choices=("ci", "full"), required=True)
    validate_command.add_argument("--output", type=Path)
    validate_command.add_argument("--dsn")
    migrate_command = commands.add_parser("migrate", help="apply pending PostgreSQL schema migrations")
    migrate_command.add_argument("--dsn", required=True)
    render_command = commands.add_parser(
        "render-metrics", help="render metric documentation from the YAML contract"
    )
    render_command.add_argument("--output", type=Path, default=DEFAULT_DOCUMENT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "render-metrics":
        write_metric_document(args.output)
        print(f"Rendered metric documentation: {args.output}")
        return 0
    if args.command == "migrate":
        applied = migrate_postgres(args.dsn)
        rendered = ", ".join(f"V{version:03d}" for version in applied) or "none"
        print(f"Applied PostgreSQL migrations: {rendered}")
        return 0
    output = args.output or _default_output(args.profile)
    if args.command == "generate":
        profile = load_profile(args.profile)
        formats = tuple(value.strip() for value in args.format.split(",") if value.strip())
        tracemalloc.start()
        started = time.perf_counter()
        bundle = generate(profile)
        manifest = write_bundle(bundle, profile, output, formats)
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        performance = {
            "elapsed_seconds": round(elapsed, 3),
            "python_peak_bytes": peak,
            "process_peak_rss_bytes": _peak_rss_bytes(),
        }
        (output / "performance.json").write_text(json.dumps(performance, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"manifest": manifest, "performance": performance}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "load":
        load_postgres(output, args.dsn)
        print(f"Loaded {args.profile} artifacts from {output}")
        return 0
    errors = validate_artifacts(output)
    if args.dsn:
        errors.extend(validate_postgres(output, args.dsn))
    if errors:
        print("Validation failed:\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1
    print(f"Validation passed for {args.profile}: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
