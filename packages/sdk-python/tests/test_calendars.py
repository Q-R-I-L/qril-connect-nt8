"""Trading-hours templates: sessions that cross midnight, halts and half days.

The templates are the part of WP-13 that cannot be expressed by a weekly start/end pair. These
tests pin the two properties that make them trustworthy: a session is identified by the day it
*opens*, and a holiday says how much of the session survives — or it says `UNKNOWN`.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib

from qril_connect.calendars import render, summarise
from qril_connect.exporters.export import ExportRequest, export_rows
from qril_connect.model import Calendar, Holiday, SessionSegment, from_utc_us
from qril_connect.validators.quality import validate_dataset

CT = "America/Chicago"
CONTRACTS = pathlib.Path(__file__).resolve().parents[2] / "data-contracts" / "calendars"
ETH = CONTRACTS / "cme-equity-index-eth-2026.json"
RTH = CONTRACTS / "cme-equity-index-rth-2026.json"


def load(path: pathlib.Path) -> Calendar:
    return Calendar.from_dict(json.loads(path.read_text(encoding="utf-8")))


def local(us: int, tz: str = CT) -> str:
    from zoneinfo import ZoneInfo

    return from_utc_us(us).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


def test_the_templates_ship_and_parse():
    for path in (ETH, RTH):
        calendar = load(path)
        assert calendar.timezone == CT
        assert calendar.segments
        assert calendar.holidays


def test_the_shipped_package_copy_matches_the_data_contract_copy():
    """Two copies exist so the wheel works offline; a hash test keeps them one file."""
    import hashlib

    packaged = pathlib.Path(__file__).resolve().parents[1] / "src" / "qril_connect" / "templates" / "calendars"
    for path in sorted(CONTRACTS.glob("*.json")):
        twin = packaged / path.name
        assert twin.exists(), f"{path.name} is not shipped in the wheel"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == hashlib.sha256(twin.read_bytes()).hexdigest(), (
            f"{path.name} drifted between data-contracts/calendars and the packaged templates"
        )


def test_the_templates_validate_against_the_session_schema():
    from jsonschema import Draft202012Validator

    schema = json.loads(
        (CONTRACTS.parent / "schema" / "session.schema.json").read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(schema)
    for path in (ETH, RTH):
        payload = json.loads(path.read_text(encoding="utf-8"))
        errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
        assert not errors, {path.name: [f"{list(e.path)}: {e.message}" for e in errors]}


def test_the_eth_session_is_identified_by_the_day_it_opens():
    calendar = load(ETH)
    # Tuesday 02:00 CT belongs to the session that opened Monday 17:00 — not to a session that
    # opens Tuesday evening. A day-keyed validator gets this wrong in both directions.
    from zoneinfo import ZoneInfo

    tuesday_two = dt.datetime(2026, 5, 26, 2, 0, tzinfo=ZoneInfo(CT))
    stamp = int(tuesday_two.timestamp() * 1_000_000)
    found = calendar.session_for(stamp)
    assert found is not None
    day, start, end = found
    assert day == dt.date(2026, 5, 25)
    assert local(start) == "2026-05-25 17:00"
    assert local(end) == "2026-05-26 16:00"


def test_a_halt_truncates_the_session_that_opened_the_day_before():
    calendar = load(ETH)
    # Memorial Day 2026: the Sunday session stops at 12:00 CT on Monday.
    sunday = list(calendar.sessions_for(dt.date(2026, 5, 24)))
    assert len(sunday) == 1
    start, end = sunday[0]
    assert local(start) == "2026-05-24 17:00"
    assert local(end) == "2026-05-25 12:00"
    # ... and the day still has its own evening session after the reopen at 17:00.
    monday = calendar.sessions_for(dt.date(2026, 5, 25))
    assert [local(s) == "2026-05-25 17:00" for s, _ in monday] == [True]
    assert local(monday[0][1]) == "2026-05-26 16:00"


def test_a_half_day_ends_the_previous_session_and_opens_none():
    calendar = load(ETH)
    # Thanksgiving 2026: reopen Thursday 17:00, close Friday 12:15; no Friday evening session.
    assert calendar.sessions_for(dt.date(2026, 11, 27)) == []
    thursday = calendar.sessions_for(dt.date(2026, 11, 26))[0]
    assert local(thursday[0]) == "2026-11-26 17:00"
    assert local(thursday[1]) == "2026-11-27 12:15"
    # Christmas Eve behaves the same way: no session opens on the 24th.
    assert calendar.sessions_for(dt.date(2026, 12, 24)) == []
    wednesday = calendar.sessions_for(dt.date(2026, 12, 23))[0]
    assert local(wednesday[1]) == "2026-12-24 12:15"


def test_closed_holidays_have_no_session_and_no_guessed_boundary():
    calendar = load(ETH)
    assert calendar.sessions_for(dt.date(2026, 12, 25)) == []


def test_an_early_close_without_segments_is_unmodelled_not_invented():
    calendar = Calendar(
        name="unmodelled",
        timezone=CT,
        segments=[SessionSegment(day_of_week=d, start="08:30", end="15:15") for d in range(5)],
        holidays={dt.date(2026, 7, 3): Holiday(kind="early_close", name="half day")},
    )
    summary = summarise(calendar, dt.date(2026, 7, 3), dt.date(2026, 7, 3))
    entry = summary["days"][0]
    assert entry["holiday"]["unmodelled"] is True
    # The template still applies to the weekly schedule; the override adds nothing it cannot say.
    assert calendar.sessions_for(dt.date(2026, 7, 3))


def _source(tmp_path: pathlib.Path, rows: list[dict]) -> pathlib.Path:
    import csv

    path = tmp_path / "source.csv"
    columns = ["instrument", "contract", "bar_utc_us", "open", "high", "low", "close", "volume"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row[name] for name in columns})
    return path


def _session_rows(calendar: Calendar, day: dt.date, instrument: str = "MNQ", contract: str = "MNQ 12-26"):
    start, end = calendar.sessions_for(day)[0]
    rows = []
    price = 21_000.0
    stamp = start + 60_000_000
    while stamp <= end:
        rows.append(
            {
                "instrument": instrument,
                "contract": contract,
                "bar_utc_us": stamp,
                "open": price,
                "high": price + 1.0,
                "low": price - 1.0,
                "close": price + 0.5,
                "volume": 10,
            }
        )
        stamp += 60_000_000
        price += 0.25
    return rows


def test_the_validator_judges_one_crossing_session_as_one_cell(tmp_path):
    calendar = Calendar(
        name="crossing fixture 18:00-02:00",
        timezone=CT,
        segments=[
            SessionSegment(day_of_week=d, start="18:00", end="02:00", crosses_midnight=True)
            for d in range(5)
        ],
    )
    rows = _session_rows(calendar, dt.date(2026, 9, 14))
    out = tmp_path / "crossing"
    source = _source(tmp_path, rows)
    export_rows(iter(rows), ExportRequest(source=source, out=out, tz=CT))

    report = validate_dataset(out, calendar=calendar, tz=CT)
    coverage = [c for c in report["cells"] if c["expected"] == "required"]
    assert [c["day"] for c in coverage] == ["2026-09-14"]
    assert coverage[0]["status"] == "PASS"
    assert coverage[0]["rows"] == len(rows) == 480
    assert not [f for f in report["findings"] if f["code"] == "MISSING_DAY"]


def test_a_half_day_validates_against_its_shortened_session(tmp_path):
    calendar = load(RTH)
    rows = _session_rows(calendar, dt.date(2026, 11, 27))
    assert len(rows) == 225  # 08:30-12:15, close-stamped
    out = tmp_path / "halfday"
    source = _source(tmp_path, rows)
    export_rows(iter(rows), ExportRequest(source=source, out=out, tz=CT))

    report = validate_dataset(out, calendar=calendar, tz=CT)
    cell = next(c for c in report["cells"] if c["expected"] == "required")
    assert cell["day"] == "2026-11-27"
    assert cell["status"] == "PASS"
    assert cell["rows"] == 225


def test_the_calendar_command_shows_the_override(tmp_path, capsys):
    from qril_connect.cli import main

    report = tmp_path / "window.json"
    code = main(
        [
            "calendar",
            str(ETH),
            "--start",
            "2026-11-26",
            "--end",
            "2026-11-27",
            "--json",
            str(report),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Thanksgiving" in out
    assert "Day after Thanksgiving" in out
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert "17:00→12:15" in render(payload)


def test_trade_day_window_is_the_session_that_closes_on_the_named_day():
    """Trade day 2026-12-11 (Friday) is the session opened Thu 17:00 CT and closed Fri 16:00 CT."""
    from qril_connect.calendars import trade_day_window

    calendar = load(ETH)
    window = trade_day_window(calendar, dt.date(2026, 12, 11), dt.date(2026, 12, 11))
    assert window is not None
    start, end = window
    assert local(start) == "2026-12-10 17:00"
    assert local(end) == "2026-12-11 16:00"
    assert from_utc_us(start).isoformat() == "2026-12-10T23:00:00+00:00"
    assert from_utc_us(end).isoformat() == "2026-12-11T22:00:00+00:00"

    tuesday = trade_day_window(calendar, dt.date(2026, 12, 15), dt.date(2026, 12, 15))
    assert tuesday is not None
    assert local(tuesday[0]) == "2026-12-14 17:00"
    assert local(tuesday[1]) == "2026-12-15 16:00"


def test_trade_day_window_skips_days_without_a_session_and_needs_no_guess():
    from qril_connect.calendars import trade_day_window

    calendar = load(ETH)
    # Saturday + Sunday have no session (the Sunday evening session belongs to Monday).
    assert trade_day_window(calendar, dt.date(2026, 12, 12), dt.date(2026, 12, 13)) is None
    span = trade_day_window(calendar, dt.date(2026, 12, 11), dt.date(2026, 12, 15))
    assert span is not None
    assert local(span[0]) == "2026-12-10 17:00"
    assert local(span[1]) == "2026-12-15 16:00"
    # A closed holiday contributes nothing; the surrounding sessions survive.
    holiday_only = trade_day_window(calendar, dt.date(2026, 4, 3), dt.date(2026, 4, 3))
    assert holiday_only is None


def test_default_calendar_template_is_only_claimed_for_known_equity_index_roots():
    from qril_connect.calendars import default_template_for

    assert default_template_for("MNQ") == "cme-equity-index-eth-2026.json"
    assert default_template_for("es") == "cme-equity-index-eth-2026.json"
    assert default_template_for("CL") is None
    assert default_template_for("") is None
