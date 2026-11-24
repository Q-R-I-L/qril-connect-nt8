"""The validator streams: one partition in memory, summaries per contract.

Two different claims are asserted here:

1. **Equivalence.** Judging a dataset from its files and judging it from rows that are already
   in memory must produce the same report. Otherwise the streaming path silently judges
   something else, which is worse than being slow.
2. **Granularity.** The scan folds one partition at a time — the number of folds equals the
   number of files, and no fold sees the whole dataset. That is what makes memory depend on the
   largest file instead of on the dataset.
"""

from __future__ import annotations

import datetime as dt
import json

from conftest import session_rows, write_source

from qril_connect.demo import build_demo
from qril_connect.exporters.export import ExportRequest, export_rows
from qril_connect.io_parquet import read_bars_parquet, read_bars_parquet_dir
from qril_connect.validators import quality


def _without_timestamp(report: dict) -> dict:
    trimmed = json.loads(json.dumps(report))
    trimmed.pop("generated_at", None)
    return trimmed


def test_streaming_report_equals_report_from_rows_in_memory(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]

    streamed = quality.validate_dataset(dataset)
    in_memory = quality.validate_dataset(dataset, rows=read_bars_parquet_dir(dataset / "bars"))

    assert _without_timestamp(streamed) == _without_timestamp(in_memory)


def test_scan_folds_one_partition_at_a_time(tmp_path, monkeypatch):
    dataset = build_demo(tmp_path)["with_calendar"]
    files = sorted((dataset / "bars").rglob("*.parquet"))
    per_file = [len(read_bars_parquet(path)) for path in files]
    assert len(files) > 1, "the demo dataset must span more than one partition for this test"

    seen: list[int] = []
    original = quality.fold_partition

    def counting(scans, chunk, calendar, tz):
        seen.append(len(chunk))
        original(scans, chunk, calendar, tz)

    monkeypatch.setattr(quality, "fold_partition", counting)
    quality.validate_dataset(dataset)

    assert seen == per_file, "one fold per partition file, in file order, no batching"


def test_csv_only_export_still_gets_a_report(tmp_path):
    """A CSV-format dataset has no parquet to stream, so the export hands its rows over."""
    rows = session_rows(dt.date(2026, 3, 10), "MNQ 06-26")
    source = write_source(tmp_path / "source.csv", rows)
    out = tmp_path / "dataset"

    manifest = export_rows(
        iter(rows),
        ExportRequest(source=source, out=out, tz="America/New_York", formats=("csv",)),
    )

    report = json.loads((out / "quality_report.json").read_text(encoding="utf-8"))
    assert manifest["export_status"] == "COMPLETE"
    assert report["summary"]["cells_total"] == 1
    assert report["cells"][0]["rows"] == len(rows)
