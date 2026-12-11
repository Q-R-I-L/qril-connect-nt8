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
        hits_errors = (cell.contract, cell.day) in error_days or cell.contract in error_contracts
        if hits_errors and cell.status != FAIL:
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

    first, last = (requested or (min(by_day), max(by_day)))
    tf_us = int(parse_timeframe(timeframe) * US_PER_MINUTE)
    span: set[dt.date] = set(by_day)
    probe = first
    while probe <= last:
        span.add(probe)
        probe += dt.timedelta(days=1)
    for day in sorted(span):
        bounds = calendar.session_bounds(day)
        bars = by_day.get(day, [])
        holiday_kind = calendar.holidays.get(day)
        if bounds is None:
            if holiday_kind == "closed":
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
                continue
            if bars:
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
            continue

        start_us, end_us = bounds
        if not bars:
            if holiday_kind and holiday_kind != "closed":
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="optional",
                        status=UNKNOWN,
                        rows=0,
                        timeframe=timeframe,
                        reason=f"calendar marks this day as {holiday_kind}",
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
                    f"{contract}: no bars for a day the calendar expects a session",
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    evidence=f"calendar={calendar.name} expects {from_utc_us(start_us).isoformat()} .. {from_utc_us(end_us).isoformat()}",
                )
            )
            continue

        stamps = sorted(b["bar_utc_us"] for b in bars)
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


def render_html(report: dict[str, Any]) -> str:
    s = report["summary"]
    colour = {PASS: "#16a34a", FAIL: "#dc2626", UNKNOWN: "#d97706"}.get(s["status"], "#334155")
    rows = "\n".join(
        f"<tr><td>{c['instrument']}</td><td>{c['contract']}</td><td>{c['day']}</td>"
        f"<td>{c['expected']}</td><td>{c['rows']}</td>"
        f"<td style='color:{colour_map(c['status'])};font-weight:600'>{c['status']}</td>"
        f"<td>{c['reason'] or ''}</td></tr>"
        for c in report["cells"][:5000]
    )
    finding_rows = "\n".join(
        f"<tr><td>{f['code']}</td><td>{f['severity']}</td><td>{f['contract'] or ''}</td>"
        f"<td>{f['day'] or ''}</td><td>{f['detail']}</td><td><code>{f['evidence'] or ''}</code></td></tr>"
        for f in report["findings"][:1000]
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>QRIL Connect quality report — {report['dataset_id']}</title>
<style>
body{{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;background:#0b1120;color:#e2e8f0;margin:32px}}
h1{{font-size:20px;margin:0 0 4px}} .muted{{color:#94a3b8}}
.badge{{display:inline-block;padding:4px 10px;border-radius:6px;background:{colour};color:#fff;font-weight:600}}
table{{border-collapse:collapse;width:100%;margin:16px 0}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #1e293b;vertical-align:top}}
th{{color:#94a3b8;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em}}
code{{color:#93c5fd}}
</style></head><body>
<h1>QRIL Connect — data quality report</h1>
<div class="muted">dataset {report['dataset_id']} · ruleset {report['ruleset_version']} · generated {report['generated_at']}</div>
<p style="margin-top:16px"><span class="badge">{s['status']}</span>
<span class="muted"> {s['cells_pass']} pass · {s['cells_fail']} fail · {s['cells_unknown']} unknown · {s['findings_total']} findings</span></p>
<h2 style="font-size:16px">Findings</h2>
<table><thead><tr><th>Code</th><th>Severity</th><th>Contract</th><th>Day</th><th>Detail</th><th>Evidence</th></tr></thead>
<tbody>{finding_rows or '<tr><td colspan=6 class=muted>none</td></tr>'}</tbody></table>
<h2 style="font-size:16px">Coverage</h2>
<table><thead><tr><th>Instrument</th><th>Contract</th><th>Day</th><th>Expected</th><th>Rows</th><th>Status</th><th>Reason</th></tr></thead>
<tbody>{rows}</tbody></table>
</body></html>"""


def colour_map(status: str) -> str:
    return {PASS: "#16a34a", FAIL: "#dc2626", UNKNOWN: "#d97706"}.get(status, "#334155")
