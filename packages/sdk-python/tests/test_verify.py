"""Reference comparison, end to end.

A dataset is compared with an independent export of the same period. The reference here is
generated from the clean demo set in NinjaTrader's CSV shape (local times, semicolons), so
the whole classification path is exercised without shipping any market data.
"""

from __future__ import annotations

import csv
import datetime as dt
import pathlib
from zoneinfo import ZoneInfo

from qril_connect.demo import DEMO_TZ, build_demo
from qril_connect.io_parquet import read_bars_parquet_dir
from qril_connect.model import US_PER_HOUR
from qril_connect.verify import (
    EXTRA_BAR,
    MISSING_BAR,
    PRICE_DIFF,
    TIME_SHIFT,
    compare,
    load_reference_csv,
)

CONTRACT = "MNQ 12-26"


def _rows(paths: dict[str, pathlib.Path]) -> list[dict]:
    return [r for r in read_bars_parquet_dir(paths["clean"] / "bars") if r["contract"] == CONTRACT]


def _write_reference(path: pathlib.Path, rows: list[dict], shift_us: int = 0) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Time", "Open", "High", "Low", "Close", "Volume"])
        for row in sorted(rows, key=lambda r: r["bar_utc_us"]):
            local = dt.datetime.fromtimestamp(
                (row["bar_utc_us"] + shift_us) / 1_000_000, tz=dt.timezone.utc
            ).astimezone(ZoneInfo(DEMO_TZ))
            writer.writerow(
                [
                    local.strftime("%Y-%m-%d %H:%M:%S"),
                    row["open"],
                    row["high"],
                    row["low"],
                    row["close"],
                    row["volume"],
                ]
            )


def test_identical_reference_passes(tmp_path):
    paths = build_demo(tmp_path / "demo")
    reference_path = tmp_path / "reference.csv"
    _write_reference(reference_path, _rows(paths))

    result = compare(paths["clean"], load_reference_csv(reference_path, DEMO_TZ))
    assert result["status"] == "PASS", result
    assert result["summary"] == {}
    assert result["best_offset_minutes"] == 0
    assert result["contract"] == CONTRACT
    assert result["match_rate"] == 1.0


def test_timezone_shifted_reference_is_named_not_ignored(tmp_path):
    """The classic defect: the same bars, stamped one hour off. It must be named."""
    paths = build_demo(tmp_path / "demo")
    reference_path = tmp_path / "reference_shifted.csv"
    _write_reference(reference_path, _rows(paths), shift_us=US_PER_HOUR)

    result = compare(paths["clean"], load_reference_csv(reference_path, DEMO_TZ))
    assert result["status"] == "FAIL"
    assert result["best_offset_minutes"] == -60
    assert TIME_SHIFT in {f["code"] for f in result["findings"]}


def test_missing_bars_are_counted(tmp_path):
    """Bars the reference has and the dataset does not: MISSING_BAR, with evidence."""
    paths = build_demo(tmp_path / "demo")
    rows = _rows(paths)
    manufactured = [dict(r) for r in rows[:3]]
    for index, row in enumerate(manufactured):
        row["bar_utc_us"] = row["bar_utc_us"] + 30_000_000 + index  # unique, absent from the dataset
    reference_path = tmp_path / "reference_extra.csv"
    _write_reference(reference_path, rows + manufactured)

    result = compare(paths["clean"], load_reference_csv(reference_path, DEMO_TZ))
    assert result["summary"].get(MISSING_BAR) == 3
    assert result["status"] == "FAIL"
    assert any(f["code"] == MISSING_BAR and f["evidence"] for f in result["findings"])


def test_extra_bars_are_counted(tmp_path):
    """Bars in the dataset that the reference does not have: EXTRA_BAR."""
    paths = build_demo(tmp_path / "demo")
    rows = _rows(paths)
    reference_path = tmp_path / "reference_short.csv"
    _write_reference(reference_path, rows[5:])

    result = compare(paths["clean"], load_reference_csv(reference_path, DEMO_TZ))
    assert result["summary"].get(EXTRA_BAR) == 5
    assert result["status"] == "FAIL"


def test_price_difference_is_reported(tmp_path):
    paths = build_demo(tmp_path / "demo")
    rows = _rows(paths)
    mutated = [dict(r) for r in rows]
    mutated[0]["close"] = mutated[0]["close"] + 5.0
    reference_path = tmp_path / "reference_price.csv"
    _write_reference(reference_path, mutated)

    result = compare(paths["clean"], load_reference_csv(reference_path, DEMO_TZ))
    assert PRICE_DIFF in {f["code"] for f in result["findings"]}
    assert result["status"] == "FAIL"
    assert EXTRA_BAR not in result["summary"]


def test_headerless_ninjatrader_export_is_read_positionally(tmp_path):
    """NT8 Historical Data Manager writes no header: 'YYYYMMDD HHMMSS;O;H;L;C;V'."""
    paths = build_demo(tmp_path / "demo")
    rows = _rows(paths)
    reference_path = tmp_path / "nt8-export.csv"
    with reference_path.open("w", newline="", encoding="utf-8") as fh:
        for row in sorted(rows, key=lambda r: r["bar_utc_us"]):
            local = dt.datetime.fromtimestamp(
                row["bar_utc_us"] / 1_000_000, tz=dt.timezone.utc
            ).astimezone(ZoneInfo(DEMO_TZ))
            fh.write(
                f"{local.strftime('%Y%m%d %H%M%S')};{row['open']};{row['high']};"
                f"{row['low']};{row['close']};{row['volume']}\n"
            )
    loaded = load_reference_csv(reference_path, DEMO_TZ)
    assert len(loaded) == len(rows)
    result = compare(paths["clean"], loaded)
    assert result["status"] == "PASS", result
    assert result["summary"] == {}
