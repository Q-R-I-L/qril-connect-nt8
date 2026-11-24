"""Reproducible benchmark for the data core.

Run it yourself before believing any number in BENCHMARK.md:

    python benchmarks/benchmark.py                     # default: 500k rows
    python benchmarks/benchmark.py --rows 1000000

It measures only what it can measure here: one process, synthetic 1-minute bars, one
machine. It does not measure NinjaTrader, disk contention on a trading machine, or
multi-instrument workloads — BENCHMARK.md says so, in those words.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import pathlib
import platform
import resource
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "packages/sdk-python/src"))

from qril_connect.exporters.export import ExportRequest, export_rows  # noqa: E402
from qril_connect.io_parquet import sha256_file  # noqa: E402
from qril_connect.validators.quality import validate_dataset  # noqa: E402

TZ = "America/New_York"


def synthetic_rows(rows: int, contract: str = "MNQ 12-26") -> list[dict]:
    """1-minute close-stamped bars, 390 per session, weekdays only."""
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(TZ)
    out: list[dict] = []
    day = dt.date(2026, 1, 5)
    while len(out) < rows:
        if day.weekday() < 5:
            start = dt.datetime.combine(day, dt.time(9, 30), tzinfo=zone)
            for minute in range(390):
                moment = start + dt.timedelta(minutes=minute + 1)
                price = 21_000.0 + (len(out) % 400) * 0.25
                out.append(
                    {
                        "instrument": "MNQ",
                        "contract": contract,
                        "bar_utc_us": int(moment.timestamp() * 1_000_000),
                        "open": price,
                        "high": price + 1.0,
                        "low": price - 1.0,
                        "close": price + 0.5,
                        "volume": 50 + (len(out) % 37),
                    }
                )
                if len(out) >= rows:
                    break
        day += dt.timedelta(days=1)
    return out


def _iter_csv(path: pathlib.Path) -> Iterator[dict[str, str]]:
    """Stream a CSV the way the CLI does — one row at a time, nothing buffered."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=500_000)
    parser.add_argument("--json", action="store_true")
    #: Bars held in memory before a sorted run is written. A huge number measures the old
    #: behaviour (everything in memory); the default measures the bounded path. Same bytes.
    parser.add_argument("--buffer-rows", type=int, default=200_000)
    args = parser.parse_args()

    rows = synthetic_rows(args.rows)
    work = pathlib.Path(tempfile.mkdtemp(prefix="qrconnect-bench-"))
    source = work / "source.csv"
    columns = ["instrument", "contract", "bar_utc_us", "open", "high", "low", "close", "volume"]
    started = time.perf_counter()
    with source.open("w", encoding="utf-8", newline="") as handle:
        handle.write(",".join(columns) + "\n")
        for row in rows:
            handle.write(",".join(str(row[c]) for c in columns) + "\n")
    csv_seconds = time.perf_counter() - started

    # Measure the product path, not this script's fixture: the rows are written to disk and
    # released first, then the exporter streams them back from the CSV like it does for a user.
    row_count = len(rows)
    del rows
    out = work / "dataset"
    started = time.perf_counter()
    manifest = export_rows(
        _iter_csv(source),
        ExportRequest(source=source, out=out, tz=TZ, sort_buffer_rows=args.buffer_rows),
    )
    export_seconds = time.perf_counter() - started

    parquet_bytes = sum(
        path.stat().st_size for path in (out / "bars").rglob("*.parquet")
    )
    started = time.perf_counter()
    report = validate_dataset(out, tz=TZ)
    validate_seconds = time.perf_counter() - started

    started = time.perf_counter()
    digests = [
        sha256_file(path) for path in sorted((out / "bars").rglob("*.parquet"))
    ]
    hash_seconds = time.perf_counter() - started

    result = {
        "machine": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": (pathlib.Path("/proc/cpuinfo").read_text().count("processor\t")) or None,
            "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        },
        "workload": {
            "rows": row_count,
            "partitions": manifest["counts"]["partitions"],
            "files": len(manifest["files"]),
            "parquet_mb": round(parquet_bytes / 1_000_000, 1),
            "csv_source_mb": round(source.stat().st_size / 1_000_000, 1),
            "sort_buffer_rows": args.buffer_rows,
            "external_sort": bool(manifest["request"].get("external_sort")),
        },
        "timings": {
            "csv_write_s": round(csv_seconds, 2),
            "export_s": round(export_seconds, 2),
            "export_rows_per_s": round(row_count / export_seconds),
            "validate_s": round(validate_seconds, 2),
            "validate_rows_per_s": round(row_count / validate_seconds),
            "hash_s": round(hash_seconds, 2),
            "hash_mb_per_s": round(parquet_bytes / 1_000_000 / hash_seconds, 1)
            if hash_seconds
            else None,
        },
        "verdict": report["summary"]["status"],
        "sha256_of_first_partition": digests[0] if digests else None,
    }
    shutil.rmtree(work, ignore_errors=True)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"rows            {result['workload']['rows']:,}")
        print(f"partitions      {result['workload']['partitions']} ({result['workload']['files']} files)")
        print(f"export          {result['timings']['export_s']}s  "
              f"({result['timings']['export_rows_per_s']:,} rows/s)")
        print(f"validate        {result['timings']['validate_s']}s  "
              f"({result['timings']['validate_rows_per_s']:,} rows/s)")
        print(f"sha256          {result['timings']['hash_s']}s  "
              f"({result['timings']['hash_mb_per_s']} MB/s)")
        print(f"verdict         {result['verdict']}")
        print(f"machine         {result['machine']['platform']}, "
              f"python {result['machine']['python']}, "
              f"max RSS {result['machine']['max_rss_mb']} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
