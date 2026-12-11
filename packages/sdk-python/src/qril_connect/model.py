"""Core types and conventions for QRIL Connect.

Everything time-related in this package is UTC microseconds since the Unix epoch.
Local time exists only at the edges (reading a source, judging a session day), and
it always carries an explicit IANA zone. There is no code path where a local
timestamp is silently treated as UTC — that is the single most common data defect
in futures history, and this package refuses to reproduce it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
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
    return round(moment.astimezone(dt.timezone.utc).timestamp() * US_PER_SECOND)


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
class Calendar:
    name: str
    timezone: str
    segments: list[SessionSegment] = field(default_factory=list)
    holidays: dict[dt.date, str] = field(default_factory=dict)
    source: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Calendar:
        segments = [
            SessionSegment(
                day_of_week=int(s["day_of_week"]),
                start=s["start"],
                end=s["end"],
                crosses_midnight=bool(s.get("crosses_midnight", False)),
            )
            for s in data.get("segments", [])
        ]
        holidays: dict[dt.date, str] = {}
        for h in data.get("holidays", []) or []:
            holidays[dt.date.fromisoformat(h["date"])] = h.get("kind", "closed")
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
                {"date": d.isoformat(), "kind": k} for d, k in sorted(self.holidays.items())
            ],
            "source": self.source,
        }

    def session_bounds(self, day: dt.date) -> tuple[int, int] | None:
        """Expected (start_utc_us, end_utc_us) of the session on a local day.

        Returns None when the day has no session (weekend or closed holiday).
        The zone conversion happens here, so DST is handled by the zone database
        instead of by an arithmetic offset.
        """
        if day in self.holidays and self.holidays[day] == "closed":
            return None
        zone = ZoneInfo(self.timezone)
        for seg in self.segments:
            if seg.day_of_week != day.weekday():
                continue
            sh, sm = (int(x) for x in seg.start.split(":"))
            eh, em = (int(x) for x in seg.end.split(":"))
            start = dt.datetime.combine(day, dt.time(sh, sm), tzinfo=zone)
            end_day = day + dt.timedelta(days=1) if seg.crosses_midnight else day
            end = dt.datetime.combine(end_day, dt.time(eh, em), tzinfo=zone)
            return utc_us(start), utc_us(end)
        return None

    def expected_days(self, first: dt.date, last: dt.date) -> Iterator[dt.date]:
        day = first
        while day <= last:
            if self.session_bounds(day) is not None:
                yield day
            day += dt.timedelta(days=1)
