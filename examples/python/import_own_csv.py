#!/usr/bin/env python3
"""Import a CSV that is not already canonical: map the columns, keep the timestamps honest.

    python examples/python/import_own_csv.py foreign.csv --out dataset --tz America/New_York

This is the importer example from OB-09. It uses the library, not the CLI, because that is what a
script integrating its own feed needs: `iter_mapped` yields canonical rows, `export_rows` writes
the partition, the manifest and the quality report in one call.

Two things the mapping refuses to do, on purpose:

- **No zone guessing.** A source without an offset needs `--tz`; without it this script exits
  instead of reading wall-clock times as UTC. That mistake is invisible in the output and wrong
  in every later comparison.
- **No silent column.** A required column that the source does not have is a hard error with the
  column names that were found, because a defaulted price is a fabricated price.
"""

from __future__ import annotations

import argparse
import csv
import pathlib
import sys
from collections.abc import Iterator
from typing import Any

# The library, not the CLI: same functions the CLI calls, so an importer and an export cannot
# disagree about what a canonical row is.
from qril_connect.exporters.export import ExportRequest, export_rows
from qril_connect.validators.quality import render_text, validate_dataset

#: What a canonical bar source needs. Extra columns are ignored; missing ones are an error.
REQUIRED = ("contract", "timestamp", "open", "high", "low", "close", "volume")
ALIASES = {
    "timestamp": ("timestamp", "date/time", "datetime", "time", "date"),
    "contract": ("contract", "symbol", "instrument"),
}


def find_columns(header: list[str]) -> dict[str, str]:
    """Map canonical field -> column present in the file, punctuation- and case-insensitive."""
    normalised = {
        (name or "").strip().lower().replace("_", " ").replace("-", " "): name for name in header
    }
    mapping: dict[str, str] = {}
    for field in REQUIRED:
        candidates = ALIASES.get(field, (field,))
        for candidate in candidates:
            key = candidate.replace("_", " ").replace("-", " ")
            if key in normalised:
                mapping[field] = normalised[key]
                break
    missing = [field for field in REQUIRED if field not in mapping]
    if missing:
        raise SystemExit(
            f"missing column(s) {', '.join(missing)}; found {', '.join(header) or '(none)'}"
        )
    return mapping


def open_source(path: pathlib.Path):
    """One reader for the header and the rows, with one sniffed dialect.

    Sniffing twice — once for the header, once for the rows — is how a semicolon file ends up
    parsed as a single column. The delimiter is decided once, from a sample, and both reads use it.
    """
    handle = path.open("r", encoding="utf-8-sig", newline="")
    sample = handle.read(4096)
    handle.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return handle, csv.DictReader(handle, dialect=dialect)


def iter_mapped(reader: csv.DictReader, mapping: dict[str, str]) -> Iterator[dict[str, Any]]:
    for row in reader:
        yield {
            "contract": row[mapping["contract"]].strip(),
            "timestamp": row[mapping["timestamp"]].strip(),
            "open": float(row[mapping["open"]]),
            "high": float(row[mapping["high"]]),
            "low": float(row[mapping["low"]]),
            "close": float(row[mapping["close"]]),
            "volume": float(row[mapping["volume"]]),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", help="the source file to import")
    parser.add_argument("--out", required=True, help="dataset directory to write")
    parser.add_argument("--tz", required=True, help="zone of the source timestamps, e.g. America/New_York")
    parser.add_argument("--instrument", default=None, help="instrument name; defaults to the contract stem")
    args = parser.parse_args()

    source = pathlib.Path(args.csv)
    if not source.exists():
        print(f"no such file: {source}", file=sys.stderr)
        return 1

    handle, reader = open_source(source)
    try:
        mapping = find_columns(list(reader.fieldnames or []))
        print(f"mapped       {', '.join(f'{field}={column}' for field, column in sorted(mapping.items()))}")
        rows = list(iter_mapped(reader, mapping))
    finally:
        handle.close()
    print(f"rows read    {len(rows)}")
    instrument = args.instrument or rows[0]["contract"].split()[0] if rows else (args.instrument or "")
    if not instrument:
        print("the source is empty: nothing to export", file=sys.stderr)
        return 1

    # `iter_csv` in the library would do this parsing; doing it here shows the seam. The rows are
    # already canonical dicts, which is exactly what `export_rows` expects.
    canonical = _canonical_rows(rows, tz=args.tz, instrument=instrument)
    manifest = export_rows(
        iter(canonical),
        ExportRequest(source=source, out=pathlib.Path(args.out), tz=args.tz),
    )
    counts = manifest["counts"]
    print(f"exported     {counts['exported_rows']} rows in {counts['partitions']} partitions")
    print(f"dataset      {pathlib.Path(args.out).resolve()}")

    report = validate_dataset(pathlib.Path(args.out))
    print()
    print(render_text(report))
    return 0


def _canonical_rows(
    rows: list[dict[str, Any]], *, tz: str, instrument: str
) -> Iterator[dict[str, Any]]:
    """Attach the instrument and the microsecond stamp; the export adds schema_version."""
    import datetime as dt
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(tz)
    for row in rows:
        stamp = row["timestamp"]
        moment = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            # The zone comes from --tz and is applied here, once, visibly. A reader that assumed
            # UTC would produce a series that is silently shifted by the UTC offset.
            moment = moment.replace(tzinfo=zone)
        yield {
            "instrument": instrument,
            "contract": row["contract"],
            # `datetime.UTC` is 3.11+; this example must run on 3.10, hence the long form.
            "bar_utc_us": int(moment.timestamp() * 1_000_000),
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
        }


if __name__ == "__main__":
    raise SystemExit(main())
