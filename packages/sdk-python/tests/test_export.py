"""The export contract: partitions, determinism, a manifest before any data, PARTIAL on abort."""

from __future__ import annotations

import errno
import hashlib
import json
import pathlib

import pytest

from qril_connect.exporters.export import (
    BARS_DIR,
    COMPLETE,
    IN_PROGRESS,
    MANIFEST_NAME,
    PARTIAL,
    ExportRequest,
    ManifestMissingError,
    export_rows,
    partition_path,
    require_manifest,
)
from qril_connect.io_parquet import sha256_file

TZ = "America/New_York"


def _digests(dataset: pathlib.Path) -> dict[str, str]:
    return {
        path.relative_to(dataset / BARS_DIR).as_posix(): sha256_file(path)
        for path in sorted((dataset / BARS_DIR).rglob("*"))
        if path.is_file()
    }


def test_layout_is_instrument_contract_day(tmp_path, source_csv):
    source, rows = source_csv
    out = tmp_path / "ds"
    manifest = export_rows(rows, ExportRequest(source=source, out=out, tz=TZ))

    files = sorted(entry["path"] for entry in manifest["files"])
    assert files == [
        "MNQ/MNQ_12-26/20260914.parquet",
        "MNQ/MNQ_12-26/20260915.parquet",
        "MNQ/MNQ_12-26/20260916.parquet",
    ]
    assert manifest["export_status"] == COMPLETE
    assert manifest["counts"]["exported_rows"] == len(rows)
    assert all((out / BARS_DIR / name).is_file() for name in files)


def test_two_runs_are_bit_identical(tmp_path, source_csv):
    """Determinism is the reason a checksum in the manifest means anything."""
    source, rows = source_csv
    first = tmp_path / "a"
    second = tmp_path / "b"
    export_rows(rows, ExportRequest(source=source, out=first, tz=TZ))
    export_rows(rows, ExportRequest(source=source, out=second, tz=TZ))

    assert _digests(first) == _digests(second)
    assert json.loads((first / MANIFEST_NAME).read_text())["dataset_id"] == json.loads(
        (second / MANIFEST_NAME).read_text()
    )["dataset_id"]


def test_manifest_exists_before_the_first_parquet_file(tmp_path, source_csv):
    """No write path without a manifest: the guard is observed, not asserted in prose."""
    source, rows = source_csv
    out = tmp_path / "ds"
    seen: list[str] = []

    def observe(rel: str) -> None:
        manifest = out / MANIFEST_NAME
        assert manifest.is_file(), "a partition was written before the manifest existed"
        seen.append(json.loads(manifest.read_text())["export_status"])

    export_rows(rows, ExportRequest(source=source, out=out, tz=TZ), on_partition=observe)
    assert seen, "the callback never ran"
    assert set(seen) == {IN_PROGRESS}


def test_writer_refuses_a_directory_without_manifest(tmp_path):
    empty = tmp_path / "naked"
    empty.mkdir()
    with pytest.raises(ManifestMissingError):
        require_manifest(empty)


def test_aborted_export_is_partial_and_says_so(tmp_path, source_csv):
    """Gate: an incomplete export must never look successful."""
    source, rows = source_csv
    out = tmp_path / "ds"
    calls = {"n": 0}

    def stop_after_first(rel: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("simulated interruption")

    with pytest.raises(KeyboardInterrupt):
        export_rows(rows, ExportRequest(source=source, out=out, tz=TZ), on_partition=stop_after_first)

    manifest = json.loads((out / MANIFEST_NAME).read_text())
    assert manifest["export_status"] == PARTIAL
    assert manifest["counts"]["exported_rows"] < len(rows)
    assert "interrupted_by" in manifest
    assert len(manifest["files"]) == 1
    assert not (out / "quality_report.json").exists()


def test_a_full_disk_leaves_a_partial_manifest(tmp_path, source_csv):
    """§17.2 "disk full": the write path must not end up looking complete.

    A real full file system is not reproducible in a test, so the failure is injected where a
    full disk hits: the write itself. What is asserted is the contract — any exception on the
    write path leaves `PARTIAL`, the files that exist are listed, and no quality report claims
    the dataset is judged.
    """
    source, rows = source_csv
    out = tmp_path / "ds"

    def disk_full() -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(OSError):
        export_rows(rows, ExportRequest(source=source, out=out, tz=TZ), before_partition=disk_full)

    manifest = json.loads((out / MANIFEST_NAME).read_text())
    assert manifest["export_status"] == PARTIAL
    assert "No space left on device" in manifest["interrupted_by"]
    assert not (out / "quality_report.json").exists()


def test_resume_completes_what_the_abort_left(tmp_path, source_csv):
    source, rows = source_csv
    out = tmp_path / "ds"
    calls = {"n": 0}

    def stop_after_first(rel: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated crash")

    with pytest.raises(RuntimeError):
        export_rows(rows, ExportRequest(source=source, out=out, tz=TZ), on_partition=stop_after_first)

    manifest = export_rows(
        rows, ExportRequest(source=source, out=out, tz=TZ, resume=True)
    )
    assert manifest["export_status"] == COMPLETE
    assert manifest["counts"]["exported_rows"] == len(rows)
    assert any(entry.get("skipped") for entry in manifest["files"])
    assert manifest["counts"]["partitions_written"] == 2


def test_csv_and_parquet_in_one_run(tmp_path, source_csv):
    source, rows = source_csv
    out = tmp_path / "ds"
    manifest = export_rows(
        rows, ExportRequest(source=source, out=out, tz=TZ, formats=("parquet", "csv"))
    )
    formats = {entry["format"] for entry in manifest["files"]}
    assert formats == {"parquet", "csv"}
    assert (out / BARS_DIR / "MNQ/MNQ_12-26/20260914.csv").is_file()


def test_exported_rows_counts_each_row_once_when_two_formats_are_written(tmp_path, source_csv):
    """A row written as CSV *and* Parquet is one exported row, not two.

    The manifest used to sum `rows` over the file list, which doubles the count as soon as a second
    format is requested — while `source_rows` stays honest, so the two numbers contradicted each
    other in the same document.
    """
    source, rows = source_csv
    out = tmp_path / "ds"
    manifest = export_rows(
        rows, ExportRequest(source=source, out=out, tz=TZ, formats=("parquet", "csv"))
    )
    partitions = manifest["counts"]["partitions"]
    assert len(manifest["files"]) == 2 * partitions  # the double write really happened
    assert manifest["counts"]["exported_rows"] == len(rows)
    assert manifest["counts"]["exported_rows"] == manifest["counts"]["source_rows"]


def test_progress_states_an_exact_total_before_the_first_partition(tmp_path, source_csv):
    """A percentage needs a count, not an estimate: the total is known after reading the source."""
    source, rows = source_csv
    out = tmp_path / "ds"
    calls: list[dict] = []
    manifest = export_rows(
        rows, ExportRequest(source=source, out=out, tz=TZ), on_progress=calls.append
    )

    partitions = manifest["counts"]["partitions"]
    assert calls[0] == {"partitions": 0, "partitions_total": partitions, "rows": 0}
    assert {call["partitions_total"] for call in calls} == {partitions}
    assert [call["partitions"] for call in calls] == sorted(
        call["partitions"] for call in calls
    )
    assert calls[-1]["partitions"] == partitions
    assert calls[-1]["rows"] == len(rows)


def test_manifest_checksums_match_the_files(tmp_path, exported):
    manifest = json.loads((exported / MANIFEST_NAME).read_text())
    for entry in manifest["files"]:
        assert sha256_file(exported / BARS_DIR / entry["path"]) == entry["sha256"]


def test_partition_path_is_stable_and_windows_safe():
    import datetime as dt

    rel = partition_path("MNQ", "MNQ 12-26", dt.date(2026, 9, 14), "parquet")
    assert rel == "MNQ/MNQ_12-26/20260914.parquet"
    assert "\\" not in rel


def test_source_hash_is_recorded(tmp_path, source_csv):
    source, rows = source_csv
    out = tmp_path / "ds"
    manifest = export_rows(rows, ExportRequest(source=source, out=out, tz=TZ))
    expected = hashlib.sha256(pathlib.Path(source).read_bytes()).hexdigest()
    assert manifest["source"]["source_hash"] == expected
    assert manifest["source"]["timezone"] == TZ


def test_a_generator_source_gives_identical_bytes(tmp_path, source_csv):
    """The CLI streams the CSV; a streamed source must not change the output."""
    source, rows = source_csv
    listed, streamed = tmp_path / "listed", tmp_path / "streamed"
    export_rows(rows, ExportRequest(source=source, out=listed, tz=TZ))
    export_rows((row for row in rows), ExportRequest(source=source, out=streamed, tz=TZ))
    assert _digests(listed) == _digests(streamed)


def test_an_empty_generator_is_a_usage_error(tmp_path, source_csv):
    from qril_connect.model import UsageError

    source, _rows = source_csv
    with pytest.raises(UsageError):
        export_rows((row for row in []), ExportRequest(source=source, out=tmp_path / "empty", tz=TZ))


def test_mixed_instruments_are_refused(tmp_path, source_csv):
    source, rows = source_csv
    mixed = [*list(rows), dict(rows[0], instrument="MES", contract="MES 12-26")]
    from qril_connect.model import UsageError

    with pytest.raises(UsageError):
        export_rows(mixed, ExportRequest(source=source, out=tmp_path / "mixed", tz=TZ))


def test_reading_a_dataset_accepts_a_plain_string_path(exported):
    """The first call a new user makes must not require importing pathlib."""
    from qril_connect.io_parquet import read_bars_parquet_dir

    rows = read_bars_parquet_dir(str(exported / "bars"))
    assert rows
    assert {"instrument", "contract", "bar_utc_us"} <= set(rows[0])
