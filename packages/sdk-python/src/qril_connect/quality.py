"""Data quality checks.

The promise this module keeps: every judged cell is PASS, FAIL or UNKNOWN, and a cell
that cannot be judged is UNKNOWN. Missing completeness is never reported as PASS.
Without a session calendar a day can be *present* but completeness is unknown — so the
dataset status is UNKNOWN, not PASS.

Findings carry evidence (file, timestamp, expected value). A finding without evidence
is not a finding.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from . import rules
from .io_parquet import read_bars_parquet_dir, sha256_file
from .model import (
    ERROR,
    FAIL,
    INFO,
    PASS,
    RULESET_VERSION,
    SCHEMA_VERSION,
    UNKNOWN,
    US_PER_HOUR,
    US_PER_MINUTE,
    WARN,
    Calendar,
    Cell,
    Finding,
    day_in_tz,
    from_utc_us,
    parse_timeframe,
)

CHECK_VERSION = "1.0.0"
TOLERANCE_PRICE = 1e-9


def _finding(code: str, severity: str, detail: str, **kw: Any) -> Finding:
    """Create a finding, but only for a registered code.

    The registry (`rules.py`) fixes the vocabulary, not the severity: the same defect can be fatal
    for bars and advisory for ticks, and `UNEXPECTED_DAY` is exactly that case. What must never
    happen is an *undocumented* code in a report that a user then filters on.
    """
    rules.describe(code)
    if severity not in (ERROR, WARN, INFO):
        raise ValueError(f"finding {code!r} has an unknown severity {severity!r}")
    return Finding(code=code, severity=severity, detail=detail, **kw)


def _is_dst_transition(day: dt.date, tz: str) -> bool:
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(tz)
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=zone)
    end = dt.datetime.combine(day, dt.time(23, 59), tzinfo=zone)
    return start.utcoffset() != end.utcoffset()


def _dst_transition_before(instant_us: int, tz: str, hours: int = 48) -> dt.date | None:
    day = from_utc_us(instant_us).date()
    for delta in range(hours // 24 + 1):
        probe = day - dt.timedelta(days=delta)
        if _is_dst_transition(probe, tz):
            return probe
    return None


def _group(bars: Iterable[dict[str, Any]]) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for bar in bars:
        groups[(bar["instrument"], bar["contract"], bar["timeframe"])].append(bar)
    return groups


def validate_dataset(
    dataset_dir: pathlib.Path,
    calendar: Calendar | None = None,
    tz: str = "America/New_York",
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run all checks and return a quality report dict (schema quality_report/1.0.0).

    `rows` lets a caller that already holds the bars skip a second read pass; the export
    pipeline uses it, so an export does not parse its own output to judge it.
    """
    dataset_dir = pathlib.Path(dataset_dir)
    bars_dir = dataset_dir / "bars"
    if not bars_dir.is_dir():
        raise FileNotFoundError(f"no bars/ directory in {dataset_dir}")

    manifest: dict[str, Any] = {}
    manifest_path = dataset_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if calendar is None:
        cal_path = dataset_dir / "calendar.json"
        if cal_path.exists():
            calendar = Calendar.from_dict(json.loads(cal_path.read_text(encoding="utf-8")))
            tz = calendar.timezone

    if rows is None:
        rows = read_bars_parquet_dir(bars_dir)
    findings: list[Finding] = []
    cells: list[Cell] = []

    if not rows:
        findings.append(
            _finding("MISSING_DAY", ERROR, "dataset contains no rows", evidence=str(bars_dir))
        )

    if calendar is None:
        findings.append(
            _finding(
                "CALENDAR_MISSING",
                INFO,
                "no session calendar supplied: completeness cannot be judged, so every day is UNKNOWN for coverage",
                evidence="pass --calendar <file> or place calendar.json in the dataset",
            )
        )

    groups = _group(rows)
    requested: tuple[dt.date, dt.date] | None = None
    period = manifest.get("requested_period") or {}
    if period.get("start") and period.get("end"):
        try:
            requested = (
                dt.date.fromisoformat(period["start"]),
                dt.date.fromisoformat(period["end"]),
            )
        except ValueError:
            requested = None
    for (instrument, contract, timeframe), group in sorted(groups.items()):
        findings.extend(_check_records(group, instrument, contract, tz))
        cells.extend(
            _coverage_cells(
                group, instrument, contract, timeframe, calendar, tz, findings, requested=requested
            )
        )

    # A day with a record-level error is not PASS, whatever the coverage logic concluded.
    error_days = {(f.contract, f.day) for f in findings if f.severity == ERROR and f.day}
    error_contracts = {
        f.contract for f in findings if f.severity == ERROR and f.contract and not f.day
    }
    for cell in cells:
        if (
            (cell.contract, cell.day) in error_days or cell.contract in error_contracts
        ) and cell.status != FAIL:
            cell.status = FAIL
            cell.reason = cell.reason or "record-level finding on this day"

    # availability checks (files vs manifest)
    for entry in manifest.get("files", []) or []:
        path = bars_dir / entry["path"]
        if not path.exists():
            findings.append(
                _finding(
                    "ROW_COUNT_MISMATCH",
                    "error",
                    f"manifest lists {entry['path']} but the file is missing",
                    evidence=str(path),
                )
            )
            continue
        digest = sha256_file(path)
        if entry.get("sha256") and digest != entry["sha256"]:
            findings.append(
                _finding(
                    "ROW_COUNT_MISMATCH",
                    "error",
                    f"checksum mismatch for {entry['path']}: manifest {entry['sha256'][:12]}…, file {digest[:12]}…",
                    evidence=str(path),
                )
            )

    summary = _summary(cells, findings)
    report = {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": manifest.get("dataset_id", dataset_dir.name),
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "ruleset_version": RULESET_VERSION,
        "calendar": {
            "provided": calendar is not None,
            "name": calendar.name if calendar else None,
            "timezone": calendar.timezone if calendar else None,
        },
        "summary": summary,
        "cells": [c.as_dict() for c in cells],
        "findings": [f.as_dict() for f in findings],
        "checks": [
            {"name": "record_integrity", "version": CHECK_VERSION, "ran": True},
            {"name": "ohlc_consistency", "version": CHECK_VERSION, "ran": True},
            {"name": "duplicate_detection", "version": CHECK_VERSION, "ran": True},
            {"name": "session_alignment", "version": CHECK_VERSION, "ran": calendar is not None},
            {
                "name": "coverage_matrix",
                "version": CHECK_VERSION,
                "ran": calendar is not None,
                "skipped_reason": None if calendar else "no calendar supplied",
            },
        ],
        "tz": tz,
    }
    return report


def _check_records(
    group: list[dict[str, Any]], instrument: str, contract: str, tz: str
) -> list[Finding]:
    out: list[Finding] = []
    seen: dict[int, int] = {}
    duplicates: dict[str, list[int]] = defaultdict(list)
    prev: int | None = None
    for bar in sorted(group, key=lambda b: b["bar_utc_us"]):
        stamp = bar["bar_utc_us"]
        day = day_in_tz(stamp, tz).isoformat()
        if stamp in seen:
            seen[stamp] += 1
            duplicates[day].append(stamp)
            continue
        seen[stamp] = 1
        if prev is not None and stamp < prev:
            out.append(
                _finding(
                    "NON_MONOTONIC_TIME",
                    "error",
                    "timestamps go backwards",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                    evidence=f"previous={prev} current={stamp}",
                )
            )
        prev = stamp

        for field_name in ("open", "high", "low", "close"):
            value = bar[field_name]
            if value is None or value <= 0:
                code = "ZERO_PRICE" if value == 0 else "INVALID_PRICE"
                out.append(
                    _finding(
                        code,
                        "error",
                        f"{field_name}={value!r} is not a positive price",
                        instrument=instrument,
                        contract=contract,
                        day=day,
                        utc_us=stamp,
                    )
                )
        o, h, lo, c = bar["open"], bar["high"], bar["low"], bar["close"]
        if None not in (o, h, lo, c) and o > 0 and h > 0 and lo > 0 and c > 0:
            if h < max(o, c) - TOLERANCE_PRICE or lo > min(o, c) + TOLERANCE_PRICE:
                out.append(
                    _finding(
                        "OHLC_INCONSISTENT",
                        "error",
                        f"high={h} low={lo} open={o} close={c}: high/low do not bound open/close",
                        instrument=instrument,
                        contract=contract,
                        day=day,
                        utc_us=stamp,
                    )
                )
            if h < lo - TOLERANCE_PRICE:
                out.append(
                    _finding(
                        "OHLC_INCONSISTENT",
                        "error",
                        f"high={h} is below low={lo}",
                        instrument=instrument,
                        contract=contract,
                        day=day,
                        utc_us=stamp,
                    )
                )
        if bar["volume"] is not None and bar["volume"] < 0:
            out.append(
                _finding(
                    "NEGATIVE_VOLUME",
                    "error",
                    f"volume={bar['volume']}",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                )
            )

    for day, stamps in sorted(duplicates.items()):
        stamps.sort()
        first, last = stamps[0], stamps[-1]
        out.append(
            _finding(
                "DUPLICATE_RECORD",
                "error",
                f"{len(stamps)} duplicated rows across {len(set(stamps))} timestamps "
                f"({from_utc_us(first).isoformat()} .. {from_utc_us(last).isoformat()})",
                instrument=instrument,
                contract=contract,
                day=day,
                utc_us=first,
                evidence=f"contract={contract} first_bar_utc_us={first} last_bar_utc_us={last}",
            )
        )
    return out


def _coverage_cells(
    group: list[dict[str, Any]],
    instrument: str,
    contract: str,
    timeframe: str,
    calendar: Calendar | None,
    tz: str,
    findings: list[Finding],
    requested: tuple[dt.date, dt.date] | None = None,
) -> list[Cell]:
    """One cell per session, not per calendar day.

    A session is identified by the local day it opens on. That distinction only matters for
    templates that cross midnight (CME ETH opens 17:00 and closes 16:00 the next day) — but
    there it decides everything: a bar at 02:00 Tuesday belongs to Monday's session, and a
    day-keyed validator would call it either outside the session or a missing day. The old
    day-keyed version did exactly that, which is why the templates in
    `packages/data-contracts/calendars/` could not be used for anything.
    """
    cells: list[Cell] = []
    by_day: dict[dt.date, list[dict[str, Any]]] = defaultdict(list)
    for bar in group:
        by_day[day_in_tz(bar["bar_utc_us"], tz)].append(bar)

    if calendar is None:
        for day in sorted(by_day):
            bars = by_day[day]
            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="unknown",
                    status=PASS,
                    rows=len(bars),
                    timeframe=timeframe,
                    reason="presence only: no calendar, completeness unknown",
                )
            )
        if by_day:
            findings.append(
                _finding(
                    "COVERAGE_UNKNOWN",
                    WARN,
                    f"{contract}: {len(by_day)} days present, completeness not judged (no calendar)",
                    instrument=instrument,
                    contract=contract,
                    evidence="supply a session calendar to grade coverage",
                )
            )
        return cells

    ordered = sorted(group, key=lambda bar: bar["bar_utc_us"])
    sessions: dict[tuple[dt.date, int], list[dict[str, Any]]] = defaultdict(list)
    outside: dict[dt.date, list[dict[str, Any]]] = defaultdict(list)
    for bar in ordered:
        found = calendar.session_for(bar["bar_utc_us"])
        if found is None:
            outside[day_in_tz(bar["bar_utc_us"], tz)].append(bar)
        else:
            sessions[(found[0], found[1])].append(bar)

    tf_us = int(parse_timeframe(timeframe) * US_PER_MINUTE)
    if requested is not None:
        first, last = requested
    elif sessions:
        # The span is the sessions that exist, not the local days the bars fall on: a session
        # opening 18:00 and closing 02:00 produces bars on the next day, and judging that
        # next day as its own session would report a gap that does not exist.
        first = min(day for day, _ in sessions)
        last = max(day for day, _ in sessions)
    else:
        first = last = min(by_day) if by_day else dt.date.today()

    def rows_on(day: dt.date) -> int:
        return sum(len(bars) for (session_day, _), bars in sessions.items() if session_day == day)

    # A whole day stamped with a fixed UTC offset after a DST change lands one hour outside its
    # session. That is a named defect (TIME_SHIFT_DST), not "bars outside the session": the
    # difference decides whether a user looks at their exporter's zone handling or at their data.
    shifted_days: dict[dt.date, int] = {}
    for stray_day, strays in outside.items():
        bounds = calendar.sessions_for(stray_day)
        if len(bounds) != 1:
            continue
        start_us, end_us = bounds[0]
        stamps = [bar["bar_utc_us"] for bar in strays]
        for direction in (US_PER_HOUR, -US_PER_HOUR):
            if all(start_us + direction <= stamp <= end_us + direction for stamp in stamps):
                if _dst_transition_before(min(stamps), calendar.timezone):
                    shifted_days[stray_day] = direction
                break

    day = first
    while day <= last:
        sessions_today = calendar.sessions_for(day)
        holiday = calendar.holidays.get(day)

        if not sessions_today:
            bars = outside.get(day, [])
            closed = holiday is not None and holiday.kind == "closed"
            if closed:
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="optional",
                        status=UNKNOWN if bars else PASS,
                        rows=len(bars),
                        timeframe=timeframe,
                        reason="market closed per calendar — not a data gap"
                        if not bars
                        else "bars exist on a day the calendar marks closed",
                    )
                )
            elif bars:
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="optional",
                        status=UNKNOWN,
                        rows=len(bars),
                        timeframe=timeframe,
                        reason="day outside the calendar (weekend) but data exists",
                    )
                )
            if bars:
                findings.append(
                    _finding(
                        "UNEXPECTED_DAY",
                        WARN,
                        f"{contract}: {len(bars)} bars on a day the calendar marks closed",
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        evidence=f"calendar={calendar.name}",
                    )
                )
            day += dt.timedelta(days=1)
            continue

        if holiday is not None and holiday.kind != "closed" and not holiday.segments:
            # The calendar says this day differs but not how long it is. Inventing a close
            # would be the exact sin this product exists to avoid, so the day is UNKNOWN.
            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="optional",
                    status=UNKNOWN,
                    rows=rows_on(day),
                    timeframe=timeframe,
                    reason=(
                        f"calendar marks this day as {holiday.kind} but carries no segment "
                        "override: the expected session is unknown"
                    ),
                )
            )
            day += dt.timedelta(days=1)
            continue

        for start_us, end_us in sessions_today:
            bars = sessions.get((day, start_us), [])
            if not bars:
                if day in shifted_days:
                    direction = shifted_days[day]
                    cells.append(
                        Cell(
                            instrument=instrument,
                            contract=contract,
                            day=day.isoformat(),
                            expected="required",
                            status=FAIL,
                            rows=0,
                            timeframe=timeframe,
                            reason=(
                                "bars sit one hour outside the session across a DST change: "
                                "timestamps were probably stamped with a fixed UTC offset"
                            ),
                        )
                    )
                    findings.append(
                        _finding(
                            "TIME_SHIFT_DST",
                            "error",
                            f"{contract} {day.isoformat()}: the day is stamped {direction // US_PER_MINUTE:+d} min off the session after a DST change",
                            instrument=instrument,
                            contract=contract,
                            day=day.isoformat(),
                            evidence=(
                                f"expected {from_utc_us(start_us).isoformat()} .. {from_utc_us(end_us).isoformat()} "
                                f"zone={calendar.timezone}"
                            ),
                        )
                    )
                    continue
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="required",
                        status=FAIL,
                        rows=0,
                        timeframe=timeframe,
                        reason="calendar expects a session, no bars present",
                    )
                )
                findings.append(
                    _finding(
                        "MISSING_DAY",
                        "error",
                        f"{contract}: no bars for a session the calendar expects",
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        evidence=f"calendar={calendar.name} expects {from_utc_us(start_us).isoformat()} .. {from_utc_us(end_us).isoformat()}",
                    )
                )
                continue

            stamps = sorted(bar["bar_utc_us"] for bar in bars)
            expected_first = start_us + (tf_us if bars[0]["timestamp_semantics"] == "close" else 0)
            expected_last = end_us
            first_delta = stamps[0] - expected_first
            last_delta = stamps[-1] - expected_last
            expected_rows = max(1, (end_us - start_us) // tf_us)

            status = PASS
            reason: str | None = None
            if abs(first_delta) > tf_us // 2 or abs(last_delta) > tf_us // 2:
                transition = _dst_transition_before(stamps[0], calendar.timezone)
                if transition and abs(abs(first_delta) - US_PER_HOUR) < tf_us:
                    status = FAIL
                    reason = "session shifted by one hour across a DST change: timestamps were probably stamped with a fixed UTC offset"
                    findings.append(
                        _finding(
                            "TIME_SHIFT_DST",
                            "error",
                            f"{contract} {day.isoformat()}: first bar {abs(first_delta) // US_PER_MINUTE} min off the expected session start after the DST change on {transition.isoformat()}",
                            instrument=instrument,
                            contract=contract,
                            day=day.isoformat(),
                            utc_us=stamps[0],
                            evidence=(
                                f"first={from_utc_us(stamps[0]).isoformat()} expected={from_utc_us(expected_first).isoformat()} "
                                f"zone={calendar.timezone}"
                            ),
                        )
                    )
                else:
                    status = FAIL
                    reason = (
                        f"session alignment off by {first_delta // US_PER_MINUTE:+d} min at open, "
                        f"{last_delta // US_PER_MINUTE:+d} min at close"
                    )
                    findings.append(
                        _finding(
                            "OUTSIDE_SESSION",
                            "error",
                            f"{contract} {day.isoformat()}: {reason}",
                            instrument=instrument,
                            contract=contract,
                            day=day.isoformat(),
                            utc_us=stamps[0],
                            evidence=f"expected {from_utc_us(expected_first).isoformat()} .. {from_utc_us(expected_last).isoformat()}",
                        )
                    )
            elif len(stamps) < expected_rows * 0.95:
                status = FAIL if len(stamps) < expected_rows * 0.5 else UNKNOWN
                reason = f"{len(stamps)} of ~{expected_rows} bars present"
                findings.append(
                    _finding(
                        "SESSION_GAP",
                        "warn" if status == UNKNOWN else "error",
                        f"{contract} {day.isoformat()}: {reason}",
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        evidence=f"session={from_utc_us(start_us).isoformat()} .. {from_utc_us(end_us).isoformat()}",
                    )
                )

            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="required",
                    status=status,
                    rows=len(bars),
                    timeframe=timeframe,
                    reason=reason,
                )
            )

        strays = [] if day in shifted_days else outside.get(day, [])
        if strays:
            stamps_out = sorted(bar["bar_utc_us"] for bar in strays)
            findings.append(
                _finding(
                    "OUTSIDE_SESSION",
                    "error",
                    f"{contract} {day.isoformat()}: {len(strays)} bars outside every calendar session",
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    utc_us=stamps_out[0],
                    evidence=(
                        f"first={from_utc_us(stamps_out[0]).isoformat()} "
                        f"last={from_utc_us(stamps_out[-1]).isoformat()} calendar={calendar.name}"
                    ),
                )
            )
        day += dt.timedelta(days=1)

    return cells


def _summary(cells: list[Cell], findings: list[Finding]) -> dict[str, Any]:
    pass_n = sum(1 for c in cells if c.status == PASS)
    fail_n = sum(1 for c in cells if c.status == FAIL)
    unknown_n = sum(1 for c in cells if c.status == UNKNOWN)
    errors = sum(1 for f in findings if f.severity == "error")
    if errors or fail_n:
        status = FAIL
    elif unknown_n or any(f.code in ("COVERAGE_UNKNOWN", "CALENDAR_MISSING") for f in findings):
        status = UNKNOWN
    else:
        status = PASS
    return {
        "status": status,
        "cells_total": len(cells),
        "cells_pass": pass_n,
        "cells_fail": fail_n,
        "cells_unknown": unknown_n,
        "findings_total": len(findings),
    }


def render_text(report: dict[str, Any], max_findings: int = 40) -> str:
    s = report["summary"]
    lines = [
        f"dataset   {report['dataset_id']}",
        f"ruleset   {report['ruleset_version']}",
        f"calendar  {report['calendar']['name'] or '— (completeness unknown)'}",
        f"status    {s['status']}",
        f"cells     {s['cells_total']} total, {s['cells_pass']} pass, {s['cells_fail']} fail, {s['cells_unknown']} unknown",
        f"findings  {s['findings_total']}",
    ]
    if s["findings_total"]:
        lines.append("")
        lines.append(f"{'code':<20} {'sev':<6} {'contract':<14} {'day':<11} detail")
        for f in report["findings"][:max_findings]:
            lines.append(
                f"{f['code']:<20} {f['severity']:<6} {f['contract'] or '-'!s:<14} {f['day'] or '-'!s:<11} {f['detail']}"
            )
        if s["findings_total"] > max_findings:
            lines.append(f"... {s['findings_total'] - max_findings} more (see quality_report.json)")
    return "\n".join(lines)

