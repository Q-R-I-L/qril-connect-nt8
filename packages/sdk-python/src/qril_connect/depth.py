"""Data-source depth: what is actually in the file, measured before any export.

The question WP-00 answers is not "is this dataset complete" — that needs a session calendar and
belongs to `validate`. The question is "what do I have", asked before a ten-year export is started
so the answer cannot arrive three hours later as a surprise:

    instrument  contract   rows     days  first day   last day    rows/day min/med/max

Four rules, each of which a naive row count would get wrong:

1. **Days are counted in the requested zone, not in UTC.** A futures session crosses midnight UTC;
   grouping by `utc_us // 86_400_000_000` would report two half-days for one trading day.
2. **A repeated timestamp is counted, not collapsed.** The depth report states
   `duplicate_timestamps` so a source that was exported twice is visible before it becomes
   duplicated partitions.
3. **Nothing is estimated.** Without a session calendar the report says
   `completeness: UNKNOWN` and names `validate` as the command that can judge it. Depth is a
   measurement; completeness is a verdict, and they are not the same file.
4. **The requested period is stated, not inferred.** `--start`/`--end` are carried into the report
   so a reader can see whether "3 days" means "3 days of a 3-day request" or "3 of 250".
"""

from __future__ import annotations

import datetime as dt
import pathlib
import statistics
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .exporters.export import parse_local_time
from .io_parquet import sha256_file
from .model import UsageError, day_in_tz, from_utc_us

BARS = "bars"
TICKS = "ticks"


@dataclass
class ContractDepth:
    """Everything measured for one (instrument, contract) pair."""

    instrument: str
    contract: str
    rows: int = 0
    first_us: int | None = None
    last_us: int | None = None
    days: dict[dt.date, int] = field(default_factory=lambda: defaultdict(int))
    price_types: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    duplicate_timestamps: int = 0

    def add(self, stamp_us: int, tz: str, price_type: str | None) -> None:
        self.rows += 1
        self.days[day_in_tz(stamp_us, tz)] += 1
        if price_type:
            self.price_types[price_type] += 1
        if self.first_us is None or stamp_us < self.first_us:
            self.first_us = stamp_us
        if self.last_us is None or stamp_us > self.last_us:
            self.last_us = stamp_us

    def as_dict(self, tz: str) -> dict[str, Any]:
        per_day = sorted(self.days.values())
        day_keys = sorted(self.days)
        return {
            "instrument": self.instrument,
            "contract": self.contract,
            "rows": self.rows,
            "days_with_data": len(day_keys),
            "first_utc": _iso(self.first_us),
            "last_utc": _iso(self.last_us),
            "first_day": day_keys[0].isoformat() if day_keys else None,
            "last_day": day_keys[-1].isoformat() if day_keys else None,
            "calendar_span_days": (
                (day_keys[-1] - day_keys[0]).days + 1 if day_keys else 0
            ),
            "rows_per_day": {
                "min": per_day[0] if per_day else 0,
                "median": float(statistics.median(per_day)) if per_day else 0,
                "max": per_day[-1] if per_day else 0,
            },
            "price_types": dict(sorted(self.price_types.items())) if self.price_types else {},
            "duplicate_timestamps": self.duplicate_timestamps,
            "zone": tz,
        }


def _iso(us: int | None) -> str | None:
    if us is None:
        return None
    return from_utc_us(us).isoformat().replace("+00:00", "Z")


def measure(
    rows: Iterable[dict[str, Any]],
    *,
    tz: str | None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Measure one source. Consumes `rows` once; keeps per-contract day counters only."""
    iterator = iter(rows)
    try:
        first = next(iterator)
    except StopIteration:
        raise UsageError("the source has no rows: there is no depth to report") from None

    has_us = "bar_utc_us" in first
    if not has_us and not tz:
        raise UsageError("a source without bar_utc_us needs --tz (IANA zone of the local times)")
    # A UTC source without --tz is grouped in UTC and says so; it is never silently attributed
    # to an exchange zone, because that would move sessions across day boundaries.
    zone = tz or "UTC"
    kind = TICKS if "price_type" in first else BARS

    contracts: dict[tuple[str, str], ContractDepth] = {}
    seen: set[tuple[str, str, str, int]] = set()
    skipped_outside = 0
    window_start = _boundary(start, "start", zone)
    window_end = _boundary(end, "end", zone)

    import itertools

    for row in itertools.chain((first,), iterator):
        stamp = (
            int(row["bar_utc_us"])
            if has_us
            else parse_local_time(row.get("time") or row.get("timestamp"), zone)
        )
        if window_start is not None and stamp < window_start:
            skipped_outside += 1
            continue
        if window_end is not None and stamp > window_end:
            skipped_outside += 1
            continue
        key = (row["instrument"], row["contract"])
        entry = contracts.get(key)
        if entry is None:
            entry = contracts[key] = ContractDepth(instrument=key[0], contract=key[1])
        price_type = row.get("price_type") if kind == TICKS else None
        entry.add(stamp, zone, price_type)
        identity = (key[0], key[1], price_type or "", stamp)
        if identity in seen:
            entry.duplicate_timestamps += 1
        else:
            seen.add(identity)

    if not contracts:
        raise UsageError(
            "no rows fall inside the requested period "
            f"{start or '(open)'} … {end or '(open)'}"
        )

    by_instrument: dict[str, dict[str, Any]] = {}
    for entry in contracts.values():
        bucket = by_instrument.setdefault(
            entry.instrument,
            {"instrument": entry.instrument, "contracts": [], "rows": 0, "first_us": None, "last_us": None},
        )
        bucket["contracts"].append(entry.contract)
        bucket["rows"] += entry.rows
        if entry.first_us is not None and (
            bucket["first_us"] is None or entry.first_us < bucket["first_us"]
        ):
            bucket["first_us"] = entry.first_us
        if entry.last_us is not None and (
            bucket["last_us"] is None or entry.last_us > bucket["last_us"]
        ):
            bucket["last_us"] = entry.last_us

    return {
        "schema_version": "1.0.0",
        "kind": kind,
        "zone": zone,
        "timestamp_semantics": (
            "bar_utc_us; days grouped in UTC (pass --tz for exchange days)" if has_us and not tz
            else "bar_utc_us; days grouped in --tz" if has_us
            else "local time + --tz"
        ),
        "requested_period": {"start": start, "end": end},
        "rows_outside_period": skipped_outside,
        "contracts": [
            entry.as_dict(zone)
            for entry in sorted(
                contracts.values(),
                key=lambda e: (e.instrument, e.first_us or 0, e.contract),
            )
        ],
        "instruments": [
            {
                "instrument": bucket["instrument"],
                "contracts": sorted(bucket["contracts"]),
                "rows": bucket["rows"],
                "first_utc": _iso(bucket["first_us"]),
                "last_utc": _iso(bucket["last_us"]),
            }
            for bucket in sorted(by_instrument.values(), key=lambda b: b["instrument"])
        ],
        "completeness": {
            "status": "UNKNOWN",
            "note": (
                "depth is a measurement, not a verdict: without a session calendar this report "
                "cannot say whether a missing day is a market holiday or a data gap. "
                "Run `qrconnect validate --calendar …` for that."
            ),
        },
    }


def _boundary(raw: str | None, label: str, tz: str) -> int | None:
    """A period boundary is a local date in the requested zone, end-exclusive by one day."""
    if not raw:
        return None
    try:
        day = dt.date.fromisoformat(raw)
    except ValueError:
        raise UsageError(f"--{label} must be YYYY-MM-DD (got {raw!r})") from None
    from zoneinfo import ZoneInfo

    moment = dt.datetime.combine(day, dt.time(0, 0), tzinfo=ZoneInfo(tz))
    if label == "end":
        moment += dt.timedelta(days=1)
    return int(moment.timestamp() * 1_000_000) - (1 if label == "end" else 0)


def render(depth: dict[str, Any], *, source: pathlib.Path | None = None, size: int | None = None) -> str:
    """Plain text a person can read in a terminal. No estimated numbers, no arrows."""
    lines: list[str] = []
    title = "QRIL Connect source depth"
    if source is not None:
        title += f" — {source.name}"
    lines.append(title)
    if source is not None:
        digests = f"sha256 {sha256_file(source)[:16]}…" if source.exists() else "sha256 unavailable"
        lines.append(f"{source}  ({_bytes(size) if size is not None else _bytes(source.stat().st_size)}, {digests})")
    lines.append(f"kind {depth['kind']}   zone {depth['zone']}   timestamps {depth['timestamp_semantics']}")
    period = depth["requested_period"]
    if period["start"] or period["end"]:
        lines.append(
            f"requested period {period['start'] or '(open)'} … {period['end'] or '(open)'}"
            f"   rows outside it skipped: {depth['rows_outside_period']:,}"
        )
    lines.append("")
    header = f"{'instrument':<11}{'contract':<18}{'rows':>10}{'days':>7}{'first day':>13}{'last day':>13}   rows/day min/med/max"
    lines.append(header)
    lines.append("-" * len(header))
    for entry in depth["contracts"]:
        per_day = entry["rows_per_day"]
        lines.append(
            f"{entry['instrument']:<11}{entry['contract']:<18}{entry['rows']:>10,}{entry['days_with_data']:>7}"
            f"{entry['first_day'] or '-':>13}{entry['last_day'] or '-':>13}"
            f"   {per_day['min']}/{per_day['median']:g}/{per_day['max']}"
        )
    duplicates = sum(entry["duplicate_timestamps"] for entry in depth["contracts"])
    if duplicates:
        lines.append("")
        lines.append(
            f"duplicate timestamps: {duplicates:,} — the same contract and instant appears twice; "
            "`validate` will report them per day"
        )
    types = sorted({name for entry in depth["contracts"] for name in entry["price_types"]})
    if types:
        lines.append("")
        lines.append("ticks by price type: " + ", ".join(
            f"{name}={sum(e['price_types'].get(name, 0) for e in depth['contracts']):,}" for name in types
        ))
    lines.append("")
    lines.append("completeness UNKNOWN — " + depth["completeness"]["note"])
    return "\n".join(lines)


def _bytes(count: int) -> str:
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:,.0f} {unit}" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} GB"


__all__ = ["BARS", "TICKS", "ContractDepth", "measure", "render"]
