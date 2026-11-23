"""Core types and conventions for QRIL Connect.

Everything time-related in this package is UTC microseconds since the Unix epoch.
Local time exists only at the edges (reading a source, judging a session day), and
it always carries an explicit IANA zone. There is no code path where a local
timestamp is silently treated as UTC — that is the single most common data defect
in futures history, and this package refuses to reproduce it.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Iterator
from zoneinfo import ZoneInfo

SCHEMA_VERSION = "1.0.0"
RULESET_VERSION = "1.0.0"
TOOL_NAME = "qril-connect"
TOOL_VERSION = "0.1.0.dev0"

US_PER_SECOND = 1_000_000
US_PER_MINUTE = 60 * US_PER_SECOND
US_PER_HOUR = 60 * US_PER_MINUTE
US_PER_DAY = 24 * US_PER_HOUR

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

ERROR = "error"
WARN = "warn"
INFO = "info"

BAR_COLUMNS = [
    "instrument",
    "contract",
    "timeframe",
    "timestamp_semantics",
    "bar_utc_us",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "is_partial",
    "session",
    "source",
    "dataset_id",
    "export_job_id",
]


class QcError(Exception):
    """Base error for this package."""


class UsageError(QcError):
    """The caller asked for something that does not make sense."""


def utc_us(moment: dt.datetime) -> int:
    """Convert an aware datetime to UTC microseconds."""
    if moment.tzinfo is None:
        raise UsageError("refusing to convert a naive datetime: attach a timezone first")
    return int(round(moment.astimezone(dt.timezone.utc).timestamp() * US_PER_SECOND))


def from_utc_us(us: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(us / US_PER_SECOND, tz=dt.timezone.utc)


def day_in_tz(us: int, tz: str) -> dt.date:
    """Calendar day of an instant in a given zone (not the UTC day)."""
    return from_utc_us(us).astimezone(ZoneInfo(tz)).date()


def parse_timeframe(tf: str) -> float:
    """Return the timeframe length in minutes. '1m' -> 1, '1h' -> 60, '1d' -> 1440."""
    if not tf or tf[-1] not in "smhd" or not tf[:-1].isdigit():
        raise UsageError(f"unsupported timeframe: {tf!r} (expected e.g. 1m, 5m, 1h, 1d)")
    n = int(tf[:-1])
    if n <= 0:
        raise UsageError(f"timeframe must be positive: {tf!r}")
    return {"s": 1 / 60, "m": 1, "h": 60, "d": 1440}[tf[-1]] * n


@dataclass
class Bar:
    instrument: str
    contract: str
    timeframe: str
    timestamp_semantics: str
    bar_utc_us: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    is_partial: bool = False
    session: str | None = None
    source: str = "synthetic"
    dataset_id: str = ""
    export_job_id: str = ""

    def as_row(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in BAR_COLUMNS}


@dataclass
class Finding:
    code: str
    severity: str
    detail: str
    instrument: str | None = None
    contract: str | None = None
    day: str | None = None
    utc_us: int | None = None
    evidence: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "detail": self.detail,
            "instrument": self.instrument,
            "contract": self.contract,
            "day": self.day,
            "utc_us": self.utc_us,
            "evidence": self.evidence,
        }


@dataclass
class Cell:
    instrument: str
    contract: str
    day: str
    expected: str
    status: str
    rows: int = 0
    timeframe: str | None = None
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument": self.instrument,
            "contract": self.contract,
            "timeframe": self.timeframe,
            "day": self.day,
            "expected": self.expected,
            "rows": self.rows,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass
class SessionSegment:
    day_of_week: int
    start: str
    end: str
    crosses_midnight: bool = False


@dataclass
class Holiday:
    """A day that differs from the weekly template.

    `segments` is the only way to *judge* an early close: the kind alone says the day is shorter,
    not by how much, and a validator that guesses the shortened close is inventing a session
    boundary. A day with a kind and no segment override is therefore `UNKNOWN`, not `PASS`.
    """

    kind: str = "closed"
    name: str | None = None
    note: str | None = None
    segments: list[SessionSegment] | None = None
    halt_at: str | None = None


@dataclass
class Calendar:
    name: str
    timezone: str
    segments: list[SessionSegment] = field(default_factory=list)
    holidays: dict[dt.date, Holiday] = field(default_factory=dict)
    source: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Calendar":
        segments = [
            SessionSegment(
                day_of_week=int(s["day_of_week"]),
                start=s["start"],
                end=s["end"],
                crosses_midnight=bool(s.get("crosses_midnight", False)),
            )
            for s in data.get("segments", [])
        ]
        holidays: dict[dt.date, Holiday] = {}
        for h in data.get("holidays", []) or []:
            override = h.get("segments")
            holidays[dt.date.fromisoformat(h["date"])] = Holiday(
                kind=h.get("kind", "closed"),
                name=h.get("name"),
                note=h.get("note"),
                halt_at=h.get("halt_at"),
                segments=(
                    [
                        SessionSegment(
                            day_of_week=int(s["day_of_week"]),
                            start=s["start"],
                            end=s["end"],
                            crosses_midnight=bool(s.get("crosses_midnight", False)),
                        )
                        for s in override
                    ]
                    if override is not None
                    else None
                ),
            )
        return cls(
            name=data.get("name", "unnamed"),
            timezone=data.get("timezone", "UTC"),
            segments=segments,
            holidays=holidays,
            source=data.get("source"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "timezone": self.timezone,
            "segments": [
                {
                    "day_of_week": s.day_of_week,
                    "start": s.start,
                    "end": s.end,
                    "crosses_midnight": s.crosses_midnight,
                }
                for s in self.segments
            ],
            "holidays": [
                {
                    "date": d.isoformat(),
                    "kind": h.kind,
                    **({"name": h.name} if h.name else {}),
                    **({"note": h.note} if h.note else {}),
                    **({"halt_at": h.halt_at} if h.halt_at else {}),
                    **(
                        {
                            "segments": [
                                {
                                    "day_of_week": s.day_of_week,
                                    "start": s.start,
                                    "end": s.end,
                                    "crosses_midnight": s.crosses_midnight,
                                }
                                for s in h.segments
                            ]
                        }
                        if h.segments
                        else {}
                    ),
                }
                for d, h in sorted(self.holidays.items())
            ],
            "source": self.source,
        }

    def segments_for(self, day: dt.date) -> list[SessionSegment]:
        """Segments that apply to one local day, honouring a holiday override."""
        holiday = self.holidays.get(day)
        if holiday is not None:
            if holiday.kind == "closed":
                return []
            if holiday.segments is not None:
                # An explicit empty list is a statement too: no session opens on this day.
                return list(holiday.segments)
        return [s for s in self.segments if s.day_of_week == day.weekday()]

    def sessions_for(self, day: dt.date) -> list[tuple[int, int]]:
        """Every session that starts on this local day, as (start_utc_us, end_utc_us).

        A session is identified by the local day it opens on, which is how a trading day is
        named. An ETH template therefore yields one 17:00 → 16:00 session per weekday, and a
        bar at 02:00 on Tuesday belongs to Monday's session — not to a session beginning
        Tuesday evening.
        """
        zone = ZoneInfo(self.timezone)
        sessions: list[tuple[int, int]] = []
        for seg in self.segments_for(day):
            sh, sm = (int(x) for x in seg.start.split(":"))
            eh, em = (int(x) for x in seg.end.split(":"))
            start = dt.datetime.combine(day, dt.time(sh, sm), tzinfo=zone)
            end_day = day + dt.timedelta(days=1) if seg.crosses_midnight else day
            end = dt.datetime.combine(end_day, dt.time(eh, em), tzinfo=zone)
            # A halt on the day the session shuts down cuts it short from the other side: the
            # CME equity session that opens Sunday 17:00 ends at 12:00 on a halt Monday, and a
            # day-keyed override on Sunday could not say that.
            closing = self.holidays.get(end_day)
            if closing is not None and closing.halt_at and closing.kind != "closed":
                hh, mm = (int(part) for part in closing.halt_at.split(":"))
                halted = dt.datetime.combine(end_day, dt.time(hh, mm), tzinfo=zone)
                if halted < end:
                    end = halted
            sessions.append((utc_us(start), utc_us(end)))
        return sorted(sessions)

    def session_bounds(self, day: dt.date) -> tuple[int, int] | None:
        """Expected (start_utc_us, end_utc_us) of the local day's first and last session.

        Returns None when the day has no session (weekend or closed holiday).
        The zone conversion happens here, so DST is handled by the zone database
        instead of by an arithmetic offset.
        """
        sessions = self.sessions_for(day)
        if not sessions:
            return None
        return sessions[0][0], sessions[-1][1]

    def session_for(self, stamp_us: int) -> tuple[dt.date, int, int] | None:
        """The session that contains an instant, or None if it falls outside every session.

        Probes the local day and its two neighbours: a session that opens at 17:00 reaches
        into the next day, and a probe must not depend on the bar's date to find its session.
        """
        local_day = day_in_tz(stamp_us, self.timezone)
        best: tuple[dt.date, int, int] | None = None
        for candidate in (local_day - dt.timedelta(days=1), local_day, local_day + dt.timedelta(days=1)):
            for start, end in self.sessions_for(candidate):
                if start <= stamp_us <= end:
                    if best is None or start < best[1]:
                        best = (candidate, start, end)
        return best

    def expected_days(self, first: dt.date, last: dt.date) -> Iterator[dt.date]:
        day = first
        while day <= last:
            if self.session_bounds(day) is not None:
                yield day
            day += dt.timedelta(days=1)
