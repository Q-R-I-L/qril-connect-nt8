"""Shared fixtures: a synthetic source, exported through the real pipeline.

Every test works with data this project generated itself — no market data, no NinjaTrader,
no network. That is a product decision, not a shortcut: a test suite that needs licensed
data cannot run in CI, and a pipeline nobody can re-run is not evidence.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Any

import pytest

from qril_connect.export import ExportRequest, export_rows
from qril_connect.model import US_PER_MINUTE, day_in_tz

TZ = "America/New_York"
RTH_START = dt.time(9, 30)
RTH_MINUTES = 30  # a short session keeps the fixtures readable


def session_rows(
    day: dt.date,
    contract: str,
    *,
    instrument: str = "MNQ",
    base: float = 21_000.0,
    minutes: int = RTH_MINUTES,
    volume: int = 100,
    shift_minutes: int = 0,
) -> list[dict[str, Any]]:
    """One deterministic session of close-stamped 1-minute bars."""
    from zoneinfo import ZoneInfo

    start = dt.datetime.combine(day, RTH_START, tzinfo=ZoneInfo(TZ))
    rows: list[dict[str, Any]] = []
    for index in range(minutes):
        # close-stamped: the bar at 09:31 closes the 09:30-09:31 minute
        moment = start + dt.timedelta(minutes=index + 1 + shift_minutes)
        o = base + index * 0.25
        rows.append(
            {
                "instrument": instrument,
                "contract": contract,
                "bar_utc_us": int(moment.timestamp() * 1_000_000),
                "open": o,
                "high": o + 1.0,
                "low": o - 1.0,
                "close": o + 0.5,
                "volume": volume + index,
            }
        )
    return rows


def write_source(path: pathlib.Path, rows: list[dict[str, Any]]) -> pathlib.Path:
    import csv

    columns = ["instrument", "contract", "bar_utc_us", "open", "high", "low", "close", "volume"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row[name] for name in columns})
    return path


@pytest.fixture
def calendar_file(tmp_path: pathlib.Path) -> pathlib.Path:
    """A session calendar that matches the fixture sessions (09:30-10:00 ET, Mon-Fri)."""
    path = tmp_path / "calendar.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "name": "FIXTURE RTH 09:30-10:00 ET",
                "timezone": TZ,
                "segments": [
                    {"day_of_week": day, "start": "09:30", "end": "10:00", "crosses_midnight": False}
                    for day in range(0, 5)
                ],
                "holidays": [],
                "source": "test fixture",
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def source_csv(tmp_path: pathlib.Path) -> tuple[pathlib.Path, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for offset in range(3):
        rows.extend(session_rows(dt.date(2026, 9, 14) + dt.timedelta(days=offset), "MNQ 12-26"))
    path = write_source(tmp_path / "source.csv", rows)
    return path, rows


@pytest.fixture
def exported(tmp_path: pathlib.Path, source_csv: tuple[pathlib.Path, list[dict[str, Any]]]) -> pathlib.Path:
    path, rows = source_csv
    out = tmp_path / "dataset"
    export_rows(rows, ExportRequest(source=path, out=out, tz=TZ))
    return out


def partition_days(dataset: pathlib.Path) -> list[str]:
    return sorted(p.stem for p in (dataset / "bars").rglob("*.parquet"))


__all__ = ["TZ", "day_in_tz", "US_PER_MINUTE", "exported", "partition_days", "session_rows", "write_source"]
