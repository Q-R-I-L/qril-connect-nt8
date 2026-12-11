"""The external sort: bounded memory, and the very same bytes.

The exporter's promise is that two runs of one source produce bit-identical files, because the
manifest records their checksums. A change to how rows are ordered or encoded would silently break
that promise, so the spilled path is compared with the in-memory path byte for byte, not by
inspection.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest

from qril_connect.exporters.export import BARS_DIR, ExportRequest, export_rows
from qril_connect.exporters.sorter import SPOOL_PREFIX, SortedBarSpool, clean_stale_spools
from qril_connect.io_parquet import sha256_file

TZ = "America/New_York"


def session_rows(day: dt.date, contract: str, *, base: float, minutes: int) -> list[dict[str, object]]:
    """One deterministic session of close-stamped 1-minute bars (same shape as conftest)."""
    from zoneinfo import ZoneInfo

    start = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ZoneInfo(TZ))
    rows: list[dict[str, object]] = []
    for index in range(minutes):
        moment = start + dt.timedelta(minutes=index + 1)
        o = base + index * 0.25
        rows.append(
            {
                "instrument": "MNQ",
                "contract": contract,
                "bar_utc_us": int(moment.timestamp() * 1_000_000),
                "open": o,
                "high": o + 1.0,
                "low": o - 1.0,
                "close": o + 0.5,
                "volume": 100 + index,
            }
        )
    return rows


def write_source(path: pathlib.Path, rows: list[dict[str, object]]) -> pathlib.Path:
    import csv

    columns = ["instrument", "contract", "bar_utc_us", "open", "high", "low", "close", "volume"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row[name] for name in columns})
    return path


def _multi_contract_source(tmp_path: pathlib.Path) -> pathlib.Path:
    """Two contracts over three sessions, fed out of order and with a deliberate duplicate."""
    rows = []
    for offset in range(3):
        day = dt.date(2026, 9, 14) + dt.timedelta(days=offset)
        rows.extend(session_rows(day, "MNQ 12-26", base=21_000.0, minutes=20))
        rows.extend(session_rows(day, "MNQ 03-27", base=21_500.0, minutes=20))
    rows.reverse()
    rows.append(dict(rows[0]))  # an exact duplicate, which must stay a duplicate
    return write_source(tmp_path / "source.csv", rows)


def _sha_of(dataset: pathlib.Path) -> dict[str, str]:
    return {
        str(path.relative_to(dataset)): sha256_file(path)
        for path in sorted(dataset.rglob("*.parquet"))
    }


def test_a_spill_changes_nothing_in_the_dataset(tmp_path: pathlib.Path) -> None:
    source = _multi_contract_source(tmp_path)

    big = tmp_path / "in-memory"
    small = tmp_path / "spilled"
    # 1e9 rows will never be reached, 7 rows is reached on the first flush: both paths, one input.
    export_rows(
        list(_read_rows(source)),
        ExportRequest(source=source, out=big, tz=TZ, sort_buffer_rows=1_000_000_000),
    )
    manifest_spilled = export_rows(
        list(_read_rows(source)),
        ExportRequest(source=source, out=small, tz=TZ, sort_buffer_rows=7),
    )

    assert _sha_of(big) == _sha_of(small), "the spilled path wrote different bytes"
    assert manifest_spilled["request"]["external_sort"]["buffer_rows"] == 7

    with_manifest = json.loads((big / "manifest.json").read_text(encoding="utf-8"))
    assert "external_sort" not in with_manifest["request"], "no spill, no mention of one"

    # Same rows, same partitions, same hashes — only the run files differed.
    left = [(f["path"], f["sha256"], f["rows"]) for f in with_manifest["files"]]
    right = [(f["path"], f["sha256"], f["rows"]) for f in manifest_spilled["files"]]
    assert left == right
    assert with_manifest["counts"] == manifest_spilled["counts"]
    assert with_manifest["dataset_id"] == manifest_spilled["dataset_id"]


def test_the_spool_yields_sorted_bars_and_keeps_duplicates_in_order(tmp_path: pathlib.Path) -> None:
    from qril_connect.model import Bar

    def bar(stamp: int, contract: str = "MNQ 12-26", close: float = 1.0) -> Bar:
        return Bar(
            instrument="MNQ",
            contract=contract,
            timeframe="1m",
            timestamp_semantics="close",
            bar_utc_us=stamp,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=1,
            is_partial=False,
            session=None,
            source="csv",
        )

    spool = SortedBarSpool(tmp_path / "runs", max_rows=2)
    for item in (bar(300, close=3.0), bar(100, close=1.0), bar(100, close=1.5), bar(200, "MNQ 03-27")):
        spool.add(item)
    spool.seal()

    got = [(b.bar_utc_us, b.contract, b.close) for b in spool]
    assert got == [(200, "MNQ 03-27", 1.0), (100, "MNQ 12-26", 1.0), (100, "MNQ 12-26", 1.5), (300, "MNQ 12-26", 3.0)]
    assert spool.spilled

    spool.close()
    assert not (tmp_path / "runs").exists(), "run files must not survive the spool"


def test_prices_and_flags_survive_the_spool_exactly(tmp_path: pathlib.Path) -> None:
    from qril_connect.model import Bar

    awkward = Bar(
        instrument="MNQ",
        contract="MNQ 12-26",
        timeframe="1m",
        timestamp_semantics="close",
        bar_utc_us=1_760_000_000_000_001,
        open=0.1 + 0.2,
        high=21034.256789,
        low=1e-9,
        close=-0.0,
        volume=0,
        is_partial=True,
        session="RTH",
        source="ninjatrader",
    )
    spool = SortedBarSpool(tmp_path / "runs", max_rows=1)
    spool.add(awkward)
    spool.seal()
    (back,) = list(spool)
    spool.close()

    assert back.as_row() == awkward.as_row(), "a spool that reformats a price changes the dataset hash"


def test_an_export_leaves_no_run_directory_behind(tmp_path: pathlib.Path) -> None:
    source = _multi_contract_source(tmp_path)
    out = tmp_path / "dataset"
    export_rows(list(_read_rows(source)), ExportRequest(source=source, out=out, tz=TZ, sort_buffer_rows=5))

    leftovers = [entry.name for entry in out.iterdir() if entry.name.startswith(SPOOL_PREFIX)]
    assert leftovers == []


def test_a_killed_export_also_removes_its_run_directory(tmp_path: pathlib.Path) -> None:
    source = _multi_contract_source(tmp_path)
    out = tmp_path / "dataset"

    def stop(_rel: str) -> None:
        raise KeyboardInterrupt("simulated second Ctrl-C")

    with pytest.raises(KeyboardInterrupt):
        export_rows(
            list(_read_rows(source)),
            ExportRequest(source=source, out=out, tz=TZ, sort_buffer_rows=5),
            on_partition=stop,
        )

    assert [e.name for e in out.iterdir() if e.name.startswith(SPOOL_PREFIX)] == []
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["export_status"] == "PARTIAL"


def test_a_stale_run_directory_from_a_killed_run_is_cleaned_up(tmp_path: pathlib.Path) -> None:
    out = tmp_path / "dataset"
    stale = out / f"{SPOOL_PREFIX}leftover"
    stale.mkdir(parents=True)
    (stale / "run-00000.csv").write_text("instrument\n", encoding="utf-8")

    assert clean_stale_spools(out) == [stale.name]
    assert not stale.exists()

    source = _multi_contract_source(tmp_path)
    manifest = export_rows(
        list(_read_rows(source)), ExportRequest(source=source, out=out, tz=TZ, sort_buffer_rows=5)
    )
    assert manifest["request"]["external_sort"]["stale_spools_removed"] == []


def test_a_source_that_fits_writes_no_run_file(tmp_path: pathlib.Path) -> None:
    source = _multi_contract_source(tmp_path)
    spool = SortedBarSpool(tmp_path / "runs", max_rows=10_000_000)
    rows = list(_read_rows(source))
    from qril_connect.exporters.export import iter_bars

    request = ExportRequest(source=source, out=tmp_path / "x", tz=TZ)
    for bar in iter_bars(rows, request):
        spool.add(bar)
    spool.seal()
    assert len(list(spool)) == len(rows)
    assert not spool.spilled
    assert not (tmp_path / "runs").exists(), "nothing to spill means nothing on disk"
    spool.close()


def test_the_partition_path_is_part_of_the_contract(tmp_path: pathlib.Path) -> None:
    source = _multi_contract_source(tmp_path)
    out = tmp_path / "dataset"
    export_rows(list(_read_rows(source)), ExportRequest(source=source, out=out, tz=TZ, sort_buffer_rows=5))
    names = sorted(p.name for p in (out / BARS_DIR).rglob("*.parquet"))
    assert len(names) == 6, names  # two contracts, three sessions
    assert all(name.endswith(".parquet") and len(name) == len("20260914.parquet") for name in names)


def _read_rows(path: pathlib.Path) -> list[dict[str, str]]:
    import csv

    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))
