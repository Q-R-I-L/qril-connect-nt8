"""Depth before export: what the source holds, measured in the requested zone.

The tests use the same synthetic sessions as the export suite, so "90 rows over 3 days" is a
property of the fixture that can be checked by hand.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest

from qril_connect.cli import main
from qril_connect.depth import measure
from qril_connect.model import UsageError

from conftest import TZ, session_rows, write_source


def test_depth_counts_rows_days_and_span(source_csv):
    source, rows = source_csv
    from qril_connect.source import iter_csv

    depth = measure(iter_csv(source), tz=TZ)

    assert depth["kind"] == "bars"
    assert depth["zone"] == TZ
    [entry] = depth["contracts"]
    assert entry["rows"] == len(rows) == 90
    assert entry["days_with_data"] == 3
    assert entry["first_day"] == "2026-09-14"
    assert entry["last_day"] == "2026-09-16"
    assert entry["calendar_span_days"] == 3
    assert entry["rows_per_day"] == {"min": 30, "median": 30, "max": 30}
    assert entry["duplicate_timestamps"] == 0


def test_days_are_exchange_days_not_utc_days(tmp_path):
    """A 20:00 ET session is one day in New York and two days in UTC — the report must pick one."""
    day = dt.date(2026, 9, 14)
    rows = session_rows(day, "MNQ 12-26")
    for row in rows:  # move the session to 19:30-20:00 ET, which is after midnight UTC
        row["bar_utc_us"] += 10 * 3_600 * 1_000_000
    source = write_source(tmp_path / "late.csv", rows)

    from qril_connect.source import iter_csv

    depth = measure(iter_csv(source), tz=TZ)
    [entry] = depth["contracts"]
    assert entry["days_with_data"] == 1
    assert entry["first_day"] == "2026-09-14"

    in_utc = measure(iter_csv(source), tz=None)
    assert in_utc["contracts"][0]["days_with_data"] == 2
    assert "grouped in UTC" in in_utc["timestamp_semantics"]


def test_a_repeated_timestamp_is_counted_not_hidden(tmp_path):
    rows = session_rows(dt.date(2026, 9, 14), "MNQ 12-26")
    rows.append(dict(rows[3]))
    source = write_source(tmp_path / "dup.csv", rows)

    from qril_connect.source import iter_csv

    depth = measure(iter_csv(source), tz=TZ)
    assert depth["contracts"][0]["rows"] == 31
    assert depth["contracts"][0]["duplicate_timestamps"] == 1


def test_requested_period_is_applied_and_counted(tmp_path):
    rows = []
    for offset in range(5):
        rows.extend(session_rows(dt.date(2026, 9, 14) + dt.timedelta(days=offset), "MNQ 12-26"))
    source = write_source(tmp_path / "five.csv", rows)

    from qril_connect.source import iter_csv

    depth = measure(iter_csv(source), tz=TZ, start="2026-09-15", end="2026-09-16")
    [entry] = depth["contracts"]
    assert entry["rows"] == 60
    assert entry["days_with_data"] == 2
    assert depth["rows_outside_period"] == 90
    assert depth["requested_period"] == {"start": "2026-09-15", "end": "2026-09-16"}


def test_local_timestamps_without_a_zone_are_refused(tmp_path):
    path = tmp_path / "local.csv"
    path.write_text(
        "instrument,contract,time,open,high,low,close,volume\n"
        "MNQ,MNQ 12-26,2026-09-14 09:31:00,21000,21001,20999,21000.5,10\n",
        encoding="utf-8",
    )
    from qril_connect.source import iter_csv

    with pytest.raises(UsageError, match="--tz"):
        measure(iter_csv(path), tz=None)


def test_ticks_are_measured_per_price_type(tmp_path):
    lines = ["instrument,contract,price_type,bar_utc_us,price,volume"]
    base = int(dt.datetime(2026, 9, 14, 13, 31, tzinfo=dt.timezone.utc).timestamp() * 1_000_000)
    for index, price_type in enumerate(("last", "bid", "ask", "last")):
        lines.append(f"MNQ,MNQ 12-26,{price_type},{base + index},21000.25,{index}")
    source = tmp_path / "ticks.csv"
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")

    from qril_connect.source import iter_csv

    depth = measure(iter_csv(source), tz=TZ)
    [entry] = depth["contracts"]
    assert depth["kind"] == "ticks"
    assert entry["rows"] == 4
    assert entry["price_types"] == {"ask": 1, "bid": 1, "last": 2}
    # Price type is part of the identity: a last and a bid may share an instant.
    assert entry["duplicate_timestamps"] == 0


def test_cli_depth_prints_the_table_and_writes_json(source_csv, tmp_path, capsys):
    source, rows = source_csv
    report = tmp_path / "depth.json"
    assert main(["depth", "--csv", str(source), "--tz", TZ, "--json", str(report)]) == 0
    out = capsys.readouterr().out
    assert "source depth" in out
    assert "MNQ 12-26" in out
    assert "completeness UNKNOWN" in out
    payload = json.loads(pathlib.Path(report).read_text(encoding="utf-8"))
    assert payload["contracts"][0]["rows"] == len(rows)
