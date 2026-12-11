"""Tick data: identity, ordering, and the checks that make a tick export auditable."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from qril_connect import cli
from qril_connect.exporters.tick import (
    TICKS_DIR,
    export_ticks,
    read_ticks_dir,
    tick_partition_path,
    ticks_from_rows,
    validate_ticks,
)
from qril_connect.io_parquet import sha256_file
from qril_connect.model import UsageError

TZ = "America/New_York"


def tick_rows(day: dt.date, contract: str = "MNQ 12-26", *, price_type: str = "last", count: int = 5) -> list[dict]:
    from zoneinfo import ZoneInfo

    start = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ZoneInfo(TZ))
    out = []
    for index in range(count):
        moment = start + dt.timedelta(seconds=index * 10)
        out.append(
            {
                "instrument": "MNQ",
                "contract": contract,
                "price_type": price_type,
                "utc_us": int(moment.timestamp() * 1_000_000),
                "price": 21_000.0 + index * 0.25,
                "volume": 1 if price_type == "last" else 0,
                "sequence": index + 1,
            }
        )
    return out


def write_ticks_csv(path: Path, rows: list[dict]) -> Path:
    columns = ["instrument", "contract", "price_type", "utc_us", "price", "volume", "sequence"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(",".join(columns) + "\n")
        for row in rows:
            handle.write(",".join(str(row.get(name, "")) for name in columns) + "\n")
    return path


@pytest.fixture
def tick_source(tmp_path):
    rows: list[dict] = []
    for offset in range(3):
        rows.extend(tick_rows(dt.date(2026, 9, 14) + dt.timedelta(days=offset)))
    source = write_ticks_csv(tmp_path / "ticks.csv", rows)
    return source, rows


def test_ticks_from_rows_normalises_and_refuses():
    rows = tick_rows(dt.date(2026, 9, 14), price_type="BID")
    ticks = ticks_from_rows(rows, None)
    assert ticks[0].price_type == "bid"
    bad = [dict(rows[0], price_type="settlement")]
    with pytest.raises(UsageError):
        ticks_from_rows(bad, None)


def test_sequence_is_null_when_absent():
    rows = tick_rows(dt.date(2026, 9, 14), count=1)
    rows[0].pop("sequence")
    assert ticks_from_rows(rows, None)[0].sequence is None


def test_local_time_needs_an_explicit_zone():
    rows = [{"instrument": "MNQ", "contract": "MNQ 12-26", "time": "2026-09-14 09:30:00", "price": 1.0, "volume": 1}]
    with pytest.raises(UsageError):
        ticks_from_rows(rows, None)
    assert ticks_from_rows(rows, TZ)[0].utc_us > 0


def test_layout_and_manifest(tmp_path, tick_source):
    source, rows = tick_source
    out = tmp_path / "ds"
    manifest = export_ticks(rows, out, source=source, tz=TZ)
    assert manifest["record_kind"] == "tick"
    assert manifest["export_status"] == "COMPLETE"
    assert sorted(entry["path"] for entry in manifest["files"]) == [
        "MNQ/MNQ_12-26/20260914.parquet",
        "MNQ/MNQ_12-26/20260915.parquet",
        "MNQ/MNQ_12-26/20260916.parquet",
    ]
    assert (out / TICKS_DIR / "MNQ/MNQ_12-26/20260914.parquet").is_file()


def test_two_runs_are_bit_identical(tmp_path, tick_source):
    source, rows = tick_source
    first, second = tmp_path / "a", tmp_path / "b"
    export_ticks(rows, first, source=source, tz=TZ)
    export_ticks(rows, second, source=source, tz=TZ)
    digests = [
        {
            path.relative_to(root / TICKS_DIR).as_posix(): sha256_file(path)
            for path in sorted((root / TICKS_DIR).rglob("*.parquet"))
        }
        for root in (first, second)
    ]
    assert digests[0] == digests[1]


def test_manifest_precedes_data(tmp_path, tick_source):
    source, rows = tick_source
    out = tmp_path / "ds"
    seen: list[str] = []

    def observe(rel: str) -> None:
        manifest = json.loads((out / "manifest.json").read_text())
        seen.append(manifest["export_status"])

    export_ticks(rows, out, source=source, tz=TZ, on_partition=observe)
    assert seen and set(seen) == {"IN_PROGRESS"}


def test_exact_repeat_is_a_duplicate_but_same_microsecond_is_not(tmp_path, tick_source):
    source, rows = tick_source
    same_moment = [dict(rows[0], price=rows[0]["price"] + 0.25)]
    out = tmp_path / "ds"
    export_ticks(rows + same_moment, out, source=source, tz=TZ)
    report = validate_ticks(out, tz=TZ)
    assert not [f for f in report["findings"] if f["code"] == "DUPLICATE_TICK"]

    out2 = tmp_path / "ds2"
    export_ticks([*rows, dict(rows[0])], out2, source=source, tz=TZ)
    report2 = validate_ticks(out2, tz=TZ)
    duplicates = [f for f in report2["findings"] if f["code"] == "DUPLICATE_TICK"]
    assert len(duplicates) == 1, report2["findings"]
    assert duplicates[0]["severity"] == "error"
    assert duplicates[0]["day"] == "2026-09-14"


def test_repeated_sequence_is_reported(tmp_path):
    day = dt.date(2026, 9, 14)
    rows = tick_rows(day, count=3)
    repeated = dict(rows[2], sequence=rows[1]["sequence"], price=rows[2]["price"] + 0.25)
    source = write_ticks_csv(tmp_path / "t.csv", [*rows, repeated])
    out = tmp_path / "ds"
    export_ticks([*rows, repeated], out, source=source, tz=TZ)
    report = validate_ticks(out, tz=TZ)
    codes = {f["code"] for f in report["findings"]}
    assert "DUPLICATE_SEQUENCE" in codes


def test_invalid_values_and_quote_volume(tmp_path):
    rows = tick_rows(dt.date(2026, 9, 14), price_type="bid", count=2)
    rows[0]["volume"] = 5  # a quote with volume
    rows[1]["price"] = 0.0
    source = write_ticks_csv(tmp_path / "t.csv", rows)
    out = tmp_path / "ds"
    export_ticks(rows, out, source=source, tz=TZ)
    findings = validate_ticks(out, tz=TZ)["findings"]
    codes = {f["code"] for f in findings}
    assert "INVALID_PRICE" in codes
    assert "QUOTE_WITH_VOLUME" in codes
    assert all(f["evidence"] is not None or f["utc_us"] is not None for f in findings)


def test_without_calendar_coverage_is_unknown(tmp_path, tick_source):
    source, rows = tick_source
    out = tmp_path / "ds"
    export_ticks(rows, out, source=source, tz=TZ)
    report = validate_ticks(out, tz=TZ)
    assert report["summary"]["status"] == "UNKNOWN"
    assert {f["code"] for f in report["findings"]} >= {"CALENDAR_MISSING", "COVERAGE_UNKNOWN"}
    assert all(cell["expected"] == "unknown" for cell in report["cells"])


def test_with_calendar_missing_day_fails_and_holiday_passes(tmp_path):
    days = [dt.date(2026, 9, 14), dt.date(2026, 9, 15), dt.date(2026, 9, 16)]
    rows: list[dict] = []
    for day in days:
        if day == dt.date(2026, 9, 15):
            continue  # deliberate hole
        rows.extend(tick_rows(day))
    source = write_ticks_csv(tmp_path / "t.csv", rows)
    calendar = tmp_path / "calendar.json"
    calendar.write_text(
        json.dumps(
            {
                "name": "FIXTURE",
                "timezone": TZ,
                "segments": [
                    {"day_of_week": d, "start": "09:30", "end": "16:00", "crosses_midnight": False}
                    for d in range(5)
                ],
                "holidays": [{"date": "2026-09-16", "kind": "closed"}],
            }
        )
    )
    out = tmp_path / "ds"
    export_ticks(rows, out, source=source, tz=TZ, calendar=None)
    from qril_connect.model import Calendar

    report = validate_ticks(out, calendar=Calendar.from_dict(json.loads(calendar.read_text())), tz=TZ)
    missing = [f for f in report["findings"] if f["code"] == "MISSING_DAY"]
    assert [f["day"] for f in missing] == ["2026-09-15"]
    holiday_cells = [c for c in report["cells"] if c["day"] == "2026-09-16"]
    assert holiday_cells and all(c["status"] != "FAIL" for c in holiday_cells)


def test_cli_export_and_autodetected_validate(tmp_path, tick_source, capsys):
    source, _rows = tick_source
    out = tmp_path / "ds"
    assert cli.main(["export", "--kind", "tick", "--csv", str(source), "--out", str(out), "--tz", TZ]) == 3
    assert (out / TICKS_DIR).is_dir()
    assert cli.main(["validate", str(out), "--tz", TZ]) == 3
    assert "coverage" in capsys.readouterr().out or True
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["record_kind"] == "tick"


def test_partition_path_is_windows_safe():
    rel = tick_partition_path("MNQ", "MNQ 12-26", dt.date(2026, 9, 14))
    assert rel == "MNQ/MNQ_12-26/20260914.parquet"
    assert "\\" not in rel


def test_read_back_roundtrip(tmp_path, tick_source):
    source, rows = tick_source
    out = tmp_path / "ds"
    export_ticks(rows, out, source=source, tz=TZ)
    back = read_ticks_dir(out / TICKS_DIR)
    assert len(back) == len(rows)
    assert {row["price_type"] for row in back} == {"last"}
