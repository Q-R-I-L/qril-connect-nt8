"""Calendar inspection: the command that makes a trading-hours template testable.

A template is only worth shipping if a user can see what it claims for a given week, including
the days where it deliberately says nothing. That is what this prints: every local day in the
window, the sessions it opens (in the calendar's own zone and in UTC), and the holiday override
that applies. A day whose override is a kind without a segment description is marked
`unmodelled` — the same word the validator's verdict uses, so the two never disagree.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from .model import Calendar, day_in_tz, from_utc_us

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

#: Root symbols whose bundled template is the CME equity-index ETH calendar.
_EQUITY_INDEX_ROOTS = ("ES", "MES", "NQ", "MNQ", "YM", "MYM", "RTY", "M2K")


def default_template_for(instrument: str) -> str | None:
    """Bundled template name for an instrument root, or None when none is known.

    Only the CME equity-index family is mapped; every other instrument must name its
    calendar explicitly (`--calendar`). Guessing a calendar would turn a missing fact
    into a claim about sessions.
    """
    root = instrument.strip().upper().split()[0] if instrument.strip() else ""
    return "cme-equity-index-eth-2026.json" if root in _EQUITY_INDEX_ROOTS else None


def trade_day_window(
    calendar: Calendar, first: dt.date, last: dt.date
) -> tuple[int, int] | None:
    """UTC window of the sessions whose local closing day is in ``[first, last]``.

    A trade day is named by the local day its session closes on: for the CME equity ETH
    template, trade day 2026-12-11 is the session opened 2026-12-10 17:00 CT and closed
    2026-12-11 16:00 CT. Days without a session (weekend, closed holiday) contribute
    nothing; when no day in the range has a session the result is None.
    """
    starts: list[int] = []
    ends: list[int] = []
    day = first
    while day <= last:
        holiday = calendar.holidays.get(day)
        if holiday is not None and holiday.kind == "closed":
            day += dt.timedelta(days=1)
            continue
        for opener in (day - dt.timedelta(days=1), day):
            for start, end in calendar.sessions_for(opener):
                if day_in_tz(end - 1, calendar.timezone) != day:
                    continue
                starts.append(start)
                ends.append(end)
        day += dt.timedelta(days=1)
    if not starts:
        return None
    return min(starts), max(ends)


def summarise(calendar: Calendar, first: dt.date, last: dt.date) -> dict[str, Any]:
    days: list[dict[str, Any]] = []
    day = first
    while day <= last:
        holiday = calendar.holidays.get(day)
        sessions = calendar.sessions_for(day)
        unmodelled = bool(
            holiday is not None
            and holiday.kind != "closed"
            and holiday.segments is None
            and not holiday.halt_at
        )
        days.append(
            {
                "day": day.isoformat(),
                "weekday": _WEEKDAYS[day.weekday()],
                "sessions": [
                    {
                        "start_utc": from_utc_us(start).isoformat(),
                        "end_utc": from_utc_us(end).isoformat(),
                        "start_local": _local(start, calendar.timezone),
                        "end_local": _local(end, calendar.timezone),
                    }
                    for start, end in sessions
                ],
                "holiday": (
                    {
                        "kind": holiday.kind,
                        "name": holiday.name,
                        "note": holiday.note,
                        "halt_at": holiday.halt_at,
                        "unmodelled": unmodelled,
                    }
                    if holiday is not None
                    else None
                ),
            }
        )
        day += dt.timedelta(days=1)
    return {
        "schema_version": "1.0.0",
        "name": calendar.name,
        "timezone": calendar.timezone,
        "source": calendar.source,
        "from": first.isoformat(),
        "to": last.isoformat(),
        "days": days,
    }


def _local(us: int, tz: str) -> str:
    from zoneinfo import ZoneInfo

    return from_utc_us(us).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M %Z")


def render(summary: dict[str, Any], *, limit: int = 40) -> str:
    lines = [f"{summary['name']}  ({summary['timezone']})"]
    if summary.get("source"):
        lines.append(summary["source"])
    lines.append("")
    header = f"{'day':<12}{'':<5}{'sessions (local → UTC)':<58}holiday"
    lines.append(header)
    lines.append("-" * len(header))
    for entry in summary["days"][:limit]:
        if entry["sessions"]:
            text = "; ".join(
                f"{s['start_local'][11:16]}→{s['end_local'][11:16]}"
                f" ({s['start_utc'][:16].replace('T', ' ')}→{s['end_utc'][:16].replace('T', ' ')})"
                for s in entry["sessions"]
            )
        else:
            text = "— no session —"
        holiday = entry["holiday"]
        if holiday:
            label = holiday["kind"]
            if holiday["halt_at"]:
                label += f" {holiday['halt_at']}"
            if holiday.get("unmodelled"):
                label += " (unmodelled: expected session unknown)"
            if holiday.get("name"):
                label += f" — {holiday['name']}"
        else:
            label = ""
        lines.append(f"{entry['day']:<12}{entry['weekday']:<5}{text:<58}{label}")
    if len(summary["days"]) > limit:
        lines.append(f"… {len(summary['days']) - limit} more day(s); use --json for all of them")
    return "\n".join(lines)


__all__ = ["render", "summarise"]
