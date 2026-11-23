"""Deterministic parquet/CSV writing and reading.

Determinism is a product promise, not a nicety: two exports of the same source must
produce byte-identical files, otherwise a checksum in the manifest proves nothing.
Rows are sorted by (contract, bar_utc_us), the schema is fixed, statistics are off
(they carry min/max that vary with row-group layout), and compression is pinned.
"""

from __future__ import annotations

import csv
import hashlib
import io
import pathlib
from collections.abc import Iterable, Iterator
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .model import BAR_COLUMNS, SCHEMA_VERSION, Bar

BAR_ARROW_SCHEMA = pa.schema(
    [
        pa.field("instrument", pa.string(), nullable=False),
        pa.field("contract", pa.string(), nullable=False),
        pa.field("timeframe", pa.string(), nullable=False),
        pa.field("timestamp_semantics", pa.string(), nullable=False),
        pa.field("bar_utc_us", pa.int64(), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("volume", pa.int64(), nullable=False),
        pa.field("is_partial", pa.bool_(), nullable=False),
        pa.field("session", pa.string(), nullable=True),
        pa.field("source", pa.string(), nullable=False),
        pa.field("dataset_id", pa.string(), nullable=False),
        pa.field("export_job_id", pa.string(), nullable=False),
    ],
    metadata={
        b"qril_connect_schema": SCHEMA_VERSION.encode(),
        b"timestamp_semantics": b"see column timestamp_semantics",
        b"time_unit": b"utc_microseconds_since_epoch",
    },
)

WRITE_OPTIONS = {
    "compression": "zstd",
    "version": "2.6",
    "write_statistics": False,
    "data_page_version": "2.0",
    "use_dictionary": True,
    "row_group_size": 500_000,
}


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _table(bars: Iterable[Bar]) -> pa.Table:
    ordered = sorted(bars, key=lambda b: (b.contract, b.bar_utc_us))
    rows = [b.as_row() for b in ordered]
    columns = {name: [row[name] for row in rows] for name in BAR_COLUMNS}
    return pa.table(columns, schema=BAR_ARROW_SCHEMA)


def write_bars_parquet(path: pathlib.Path, bars: Iterable[Bar]) -> dict[str, Any]:
    """Write one parquet file per contract and return its facts (rows, sha256, bounds)."""
    table = _table(bars)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, **WRITE_OPTIONS)
    times = table.column("bar_utc_us").to_pylist()
    return {
        "path": path.name,
        "sha256": sha256_file(path),
        "rows": table.num_rows,
        "columns": list(BAR_COLUMNS),
        "min_utc_us": min(times) if times else None,
        "max_utc_us": max(times) if times else None,
    }


def write_bars_csv(path: pathlib.Path, bars: Iterable[Bar]) -> dict[str, Any]:
    ordered = sorted(bars, key=lambda b: (b.contract, b.bar_utc_us))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=BAR_COLUMNS)
        writer.writeheader()
        for bar in ordered:
            writer.writerow(bar.as_row())
    return {"path": path.name, "sha256": sha256_file(path), "rows": len(ordered)}


def read_bars_parquet(path: pathlib.Path | str) -> list[dict[str, Any]]:
    table: pa.Table = pq.read_table(pathlib.Path(path))
    rows: list[dict[str, Any]] = table.to_pylist()
    return rows


def read_bars_parquet_dir(directory: pathlib.Path | str) -> list[dict[str, Any]]:
    """Read every parquet file below a directory, sorted by path.

    A `str` is accepted because this is the first function a new user calls, and making them
    import `pathlib` to read their own dataset is a papercut with no upside.
    """
    rows: list[dict[str, Any]] = []
    for _path, chunk in iter_bars_parquet_dir(directory):
        rows.extend(chunk)
    return rows


def iter_bars_parquet_dir(
    directory: pathlib.Path | str,
) -> Iterator[tuple[pathlib.Path, list[dict[str, Any]]]]:
    """Yield `(path, rows)` one partition at a time, sorted by path.

    The dataset is partitioned per contract and day, so one file is a bounded unit: a caller
    that only needs summaries (the validator) never has to hold the whole dataset. Sorting by
    path keeps the order identical to `read_bars_parquet_dir`.
    """
    for path in sorted(pathlib.Path(directory).rglob("*.parquet")):
        yield path, read_bars_parquet(path)


def csv_text(rows: list[dict[str, Any]], columns: list[str] | None = None) -> str:
    cols = columns or (list(rows[0].keys()) if rows else [])
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c) for c in cols})
    return buf.getvalue()
