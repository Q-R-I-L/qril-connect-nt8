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
import datetime as dt
import json
import pathlib
import platform
import resource
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "packages/sdk-python/src"))

from qril_connect.export import ExportRequest, export_rows  # noqa: E402
from qril_connect.io_parquet import sha256_file  # noqa: E402
from qril_connect.quality import validate_dataset  # noqa: E402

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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=500_000)
    parser.add_argument("--json", action="store_true")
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

    out = work / "dataset"
    started = time.perf_counter()
    manifest = export_rows(rows, ExportRequest(source=source, out=out, tz=TZ))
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
            "rows": len(rows),
            "partitions": manifest["counts"]["partitions"],
            "files": len(manifest["files"]),
            "parquet_mb": round(parquet_bytes / 1_000_000, 1),
            "csv_source_mb": round(source.stat().st_size / 1_000_000, 1),
        },
        "timings": {
            "csv_write_s": round(csv_seconds, 2),
            "export_s": round(export_seconds, 2),
            "export_rows_per_s": round(len(rows) / export_seconds),
            "validate_s": round(validate_seconds, 2),
            "validate_rows_per_s": round(len(rows) / validate_seconds),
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
