#!/usr/bin/env python3
"""Read a QRIL Connect dataset with pyarrow — no pandas, no server.

    qrconnect demo --out demo
    python examples/python/read_dataset.py demo/with_calendar

What this shows: the manifest is the index (counts, period, time semantics), the parquet files
are the data, and the day grouping is done from `bar_utc_us` rather than from a file name. A file
name is a convention; the timestamp is the data.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
from collections import Counter

import pyarrow.parquet as pq


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", help="a dataset directory written by qrconnect export")
    parser.add_argument("--rows", type=int, default=5, help="how many rows to print")
    args = parser.parse_args()

    root = pathlib.Path(args.dataset)
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        print(f"{root} has no manifest.json: not an export directory")
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    counts = manifest.get("counts") or {}
    period = manifest.get("requested_period") or {}
    print(f"dataset      {root.name}")
    print(f"dataset_id   {manifest.get('dataset_id')}")
    print(f"schema       {manifest.get('schema_version')}")
    print(f"rows         {counts.get('exported_rows')} in {len(manifest.get('files') or [])} file(s)")
    print(f"period       {period.get('start') or 'open'} … {period.get('end') or 'open'}")
    print(f"stamped at   {manifest.get('timestamp_semantics')}  ({manifest.get('timezone')})")

    data_dir = root / ("ticks" if (root / "ticks").is_dir() else "bars")
    files = sorted(data_dir.rglob("*.parquet"))
    if not files:
        print(f"no parquet file below {data_dir}")
        return 1

    table = pq.read_table(files)
    print(f"\ncolumns      {', '.join(table.column_names)}")

    # Grouping by the day of the timestamp, not by the partition name: a partition written in a
    # different timezone must not change which day a bar belongs to.
    column = "utc_us" if "utc_us" in table.column_names else "bar_utc_us"
    stamps = table.column(column).to_pylist()
    per_day = Counter(
        dt.datetime.fromtimestamp(value / 1_000_000, tz=dt.timezone.utc)  # noqa: UP017 (3.11+).date().isoformat()
        for value in stamps
    )
    print(f"days         {len(per_day)}")
    for day in sorted(per_day)[:5]:
        print(f"  {day}  {per_day[day]:>7} rows")

    print(f"\nfirst {args.rows} rows:")
    for row in table.slice(0, args.rows).to_pylist():
        print("  " + json.dumps(row, default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
