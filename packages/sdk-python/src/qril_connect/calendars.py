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

from .model import Calendar, from_utc_us

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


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
