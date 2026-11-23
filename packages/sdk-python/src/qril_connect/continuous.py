"""Derived continuous futures series.

A continuous series is a *view*, never a replacement: the source contracts are read and
left untouched, every row keeps the contract it actually traded as, and nothing is
back-adjusted. Rolling happens at a day boundary and only forward, so a series can never
jump back to an expired contract.

Two roll rules, both documented rather than guessed:

``volume``   roll on the first day a later contract trades more volume than the active one.
             No metadata needed: the contract code carries the delivery month.
``calendar`` roll ``--roll-days`` trading days before expiry. Expiry is an input, not an
             assumption: pass ``--contracts contracts.json``. A product that invents
             expiries produces a series nobody can audit.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
from collections import defaultdict
from typing import Any

from .export import BARS_DIR, COMPLETE, partition_path, require_manifest
from .io_parquet import read_bars_parquet_dir, write_bars_parquet
from .manifest import build_manifest, write_manifest
from .model import SCHEMA_VERSION, Bar, QcError, UsageError, day_in_tz

VOLUME = "volume"
CALENDAR = "calendar"
ROLL_RULES = (VOLUME, CALENDAR)

_MONTH_CODES = {
    "F": 1, "G": 2, "H": 3, "J": 4, "K": 5, "M": 6,
    "N": 7, "Q": 8, "U": 9, "V": 10, "X": 11, "Z": 12,
}
# "MNQ 12-26", "MNQ DEC26", "MNQZ26", "MNQ 2026-12"
_CODE_PATTERNS = (
    re.compile(r"^(?P<symbol>[A-Z0-9]+)[ _-]*(?P<month>\d{1,2})[-/](?P<yy>\d{2,4})$"),
    re.compile(r"^(?P<symbol>[A-Z0-9]+)[ _-]*(?P<month_code>[FGHJKMNQUVXZ])(?P<yy>\d{2})$"),
    re.compile(r"^(?P<symbol>[A-Z0-9]+)[ _-]*(?P<month>\d{1,2})[-/](?P<year>\d{4})$"),
)


def contract_delivery(name: str) -> tuple[int, int] | None:
    """Delivery (year, month) of a contract code, or None when the code is not conventional.

    NinjaTrader writes contracts as ``MNQ 12-26``; the exchange shorthand ``MNQZ26`` is
    accepted too. Anything else returns None — no guessing.
    """
    text = name.strip().upper()
    for pattern in _CODE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        groups = match.groupdict()
        if groups.get("month_code"):
            month = _MONTH_CODES[groups["month_code"]]
        else:
            month = int(groups["month"])
        if groups.get("year"):
            year = int(groups["year"])
        else:
            yy = int(groups["yy"])
            year = 2000 + yy if yy < 70 else 1900 + yy
        if not 1 <= month <= 12:
            return None
        return year, month
    return None


def contract_order(name: str) -> int:
    """Sort key for contracts: delivery date first, then the name (stable for unknowns)."""
    delivery = contract_delivery(name)
    return (delivery[0] * 100 + delivery[1]) if delivery else 999_999


def _load_contract_metadata(path: pathlib.Path | None) -> dict[str, dt.date]:
    if path is None:
        return {}
    data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        items = data.get("contracts", [])
    else:
        items = data
    out: dict[str, dt.date] = {}
    for item in items:
        if "contract" not in item or "expiry" not in item:
            raise UsageError("each contract entry needs 'contract' and 'expiry' (YYYY-MM-DD)")
        out[str(item["contract"])] = dt.date.fromisoformat(str(item["expiry"]))
    return out


def _roll_by_volume(
    contract_day_volume: dict[str, dict[dt.date, int]],
) -> list[dict[str, Any]]:
    days = sorted({day for per_day in contract_day_volume.values() for day in per_day})
    ordered = sorted(contract_day_volume, key=lambda c: (contract_order(c), c))
    if not ordered:
        return []
    rolls: list[dict[str, Any]] = []
    active = ordered[0]
    for day in days:
        ahead = [c for c in ordered if contract_order(c) > contract_order(active) or c == active]
        best = max(
            (c for c in ahead if day in contract_day_volume[c]),
            key=lambda c: (contract_day_volume[c][day], -contract_order(c)),
            default=None,
        )
        if best is None or best == active:
            continue
        if contract_day_volume[best][day] > contract_day_volume[active].get(day, 0):
            rolls.append(
                {
                    "day": day.isoformat(),
                    "from": active,
                    "to": best,
                    # The volumes that decided the roll are part of the record: a later report can
                    # then say whether the roll went into thin volume without re-reading the source.
                    "volume_from": contract_day_volume[active].get(day, 0),
                    "volume_to": contract_day_volume[best][day],
                    "reason": (
                        f"volume: {best} {contract_day_volume[best][day]} > "
                        f"{active} {contract_day_volume[active].get(day, 0)}"
                    ),
                }
            )
            active = best
    return rolls


def _roll_by_calendar(
    contract_day_volume: dict[str, dict[dt.date, int]],
    expiries: dict[str, dt.date],
    roll_days: int,
    timezone: str,
) -> list[dict[str, Any]]:
    missing = sorted(c for c in contract_day_volume if c not in expiries)
    if missing:
        raise UsageError(
            "the calendar roll rule needs an expiry for every contract; missing: "
            + ", ".join(missing)
            + " — pass --contracts contracts.json with [{{\"contract\": ..., \"expiry\": \"YYYY-MM-DD\"}}]"
        )
    days = sorted({day for per_day in contract_day_volume.values() for day in per_day})
    ordered = sorted(contract_day_volume, key=lambda c: (expiries[c], c))
    rolls: list[dict[str, Any]] = []
    for index in range(len(ordered) - 1):
        current, following = ordered[index], ordered[index + 1]
        expiry = expiries[current]
        eligible = [d for d in days if d < expiry]
        if not eligible:
            continue
        if roll_days <= 0:
            roll_day = max(eligible)
        else:
            # The roll happens on the roll_days-th session before expiry, counted on the
            # sessions this contract actually has data for.
            own_sessions = [d for d in eligible if d in contract_day_volume[current]]
            pool = own_sessions or eligible
            roll_day = pool[max(0, len(pool) - roll_days)]
        rolls.append(
            {
                "day": roll_day.isoformat(),
                "from": current,
                "to": following,
                "volume_from": contract_day_volume[current].get(roll_day, 0),
                "volume_to": contract_day_volume[following].get(roll_day, 0),
                "reason": (
                    f"calendar: {roll_days} session(s) before expiry {expiry.isoformat()}"
                    f" ({timezone})"
                ),
            }
        )
    return rolls


def roll_plan(
    source_dir: pathlib.Path | str,
    *,
    rule: str = VOLUME,
    roll_days: int = 0,
    contracts_file: pathlib.Path | str | None = None,
    tz: str = "America/New_York",
) -> dict[str, Any]:
    """What the roll rule would decide, without writing a derived series.

    This is the part a user needs to see *before* a continuous series exists: which contract is
    active when, on which day the roll happens, and the evidence. `continuous` uses the same two
    rule functions, so the plan and the series cannot disagree.
    """
    source_dir = pathlib.Path(source_dir)
    if rule not in ROLL_RULES:
        raise UsageError(f"unknown roll rule {rule!r}: expected one of {', '.join(ROLL_RULES)}")
    rows = read_bars_parquet_dir(source_dir / BARS_DIR)
    if not rows:
        raise QcError(f"no bars under {source_dir / BARS_DIR}")

    instruments = sorted({row["instrument"] for row in rows})
    if len(instruments) != 1:
        raise UsageError(f"source mixes instruments {instruments}: plan one instrument at a time")
    instrument = instruments[0]

    volume: dict[str, dict[dt.date, int]] = defaultdict(lambda: defaultdict(int))
    bars: dict[str, int] = defaultdict(int)
    expected_by_contract: dict[str, dict[dt.date, int]] = defaultdict(lambda: defaultdict(int))
    for row in rows:
        day = day_in_tz(row["bar_utc_us"], tz)
        volume[row["contract"]][day] += int(row["volume"])
        expected_by_contract[row["contract"]][day] += 1
        bars[row["contract"]] += 1

    expiries = _load_contract_metadata(pathlib.Path(contracts_file) if contracts_file else None)
    if rule == CALENDAR:
        rolls = _roll_by_calendar(dict(volume), expiries, roll_days, tz)
    else:
        rolls = _roll_by_volume(dict(volume))

    contracts = []
    for contract in sorted(volume, key=lambda c: (contract_order(c), c)):
        days = sorted(volume[contract])
        contracts.append(
            {
                "contract": contract,
                "bars": bars[contract],
                "sessions": len(days),
                "first_day": days[0].isoformat(),
                "last_day": days[-1].isoformat(),
                "volume": sum(volume[contract].values()),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": str(source_dir),
        "instrument": instrument,
        "rule": rule,
        "roll_days": roll_days if rule == CALENDAR else None,
        "zone": tz,
        "contracts": contracts,
        "rolls": rolls,
        "note": (
            "a plan, not a series: nothing was written and no price was adjusted. "
            "`qrconnect continuous` applies exactly these decisions."
        ),
    }


def build_continuous(
    source_dir: pathlib.Path,
    out_dir: pathlib.Path,
    *,
    rule: str = VOLUME,
    roll_days: int = 0,
    contracts_file: pathlib.Path | None = None,
    tz: str = "America/New_York",
    timeframe: str | None = None,
) -> dict[str, Any]:
    """Write a derived continuous dataset. Returns its manifest. Never touches the source."""
    source_dir = pathlib.Path(source_dir)
    out_dir = pathlib.Path(out_dir)
    if rule not in ROLL_RULES:
        raise UsageError(f"unknown roll rule {rule!r}: expected one of {', '.join(ROLL_RULES)}")
    if out_dir.resolve() == source_dir.resolve():
        raise UsageError("refusing to write the derived series over its own source")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise UsageError(f"{out_dir} is not empty: a derived series gets its own directory")

    source_manifest_path = source_dir / "manifest.json"
    source_rows = read_bars_parquet_dir(source_dir / BARS_DIR)
    if not source_rows:
        raise QcError(f"no bars under {source_dir / BARS_DIR}")
    if timeframe is not None:
        source_rows = [r for r in source_rows if r["timeframe"] == timeframe]

    instruments = sorted({r["instrument"] for r in source_rows})
    if len(instruments) != 1:
        raise UsageError(
            f"source mixes instruments {instruments}: roll a single instrument per series"
        )
    instrument = instruments[0]

    by_contract_day: dict[str, dict[dt.date, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    volume: dict[str, dict[dt.date, int]] = defaultdict(lambda: defaultdict(int))
    for row in source_rows:
        day = day_in_tz(row["bar_utc_us"], tz)
        by_contract_day[row["contract"]][day].append(row)
        volume[row["contract"]][day] += int(row["volume"])

    expiries = _load_contract_metadata(contracts_file)
    if rule == CALENDAR:
        rolls = _roll_by_calendar(dict(volume), expiries, roll_days, tz)
    else:
        rolls = _roll_by_volume(dict(volume))

    roll_by_day = {dt.date.fromisoformat(r["day"]): r["to"] for r in rolls}
    contracts = sorted(by_contract_day, key=lambda c: (contract_order(c), c))
    active = contracts[0]
    selected: list[dict[str, Any]] = []
    series_days = sorted({day for per_day in by_contract_day.values() for day in per_day})
    for day in series_days:
        active = roll_by_day.get(day, active)
        selected.extend(by_contract_day.get(active, {}).get(day, []))

    if not selected:
        raise QcError("the roll rules selected no rows — check the contract codes and expiries")

    out_dir.mkdir(parents=True, exist_ok=True)
    datasets = {row["dataset_id"] for row in source_rows}
    source_hash = (
        hashlib.sha256(source_manifest_path.read_bytes()).hexdigest()
        if source_manifest_path.exists()
        else hashlib.sha256(
            json.dumps(sorted(datasets), sort_keys=True).encode("utf-8")
        ).hexdigest()
    )
    dataset_id = "-".join(
        [
            instrument.lower(),
            "cont",
            rule,
            hashlib.sha256(
                f"{source_hash}:{rule}:{roll_days}:{timeframe}".encode("utf-8")
            ).hexdigest()[:10],
        ]
    )
    job_id = f"job-{hashlib.sha256(dataset_id.encode()).hexdigest()[:12]}"

    bars = [
        Bar(
            instrument=row["instrument"],
            contract=row["contract"],
            timeframe=row["timeframe"],
            timestamp_semantics=row["timestamp_semantics"],
            bar_utc_us=row["bar_utc_us"],
            open=row["open"],
            high=row["high"],
            low=row["low"],
            close=row["close"],
            volume=row["volume"],
            is_partial=bool(row["is_partial"]),
            session=row["session"],
            source="derived:continuous",
            dataset_id=dataset_id,
            export_job_id=job_id,
        )
        for row in selected
    ]

    manifest = build_manifest(
        export_job_id=job_id,
        dataset_id=dataset_id,
        source={
            "kind": "derived:continuous",
            "path": str(source_dir),
            "nt8_version": None,
            "provider": None,
            "timezone": tz,
            "source_hash": source_hash,
            "source_files": len(datasets),
        },
        timestamp_semantics=source_rows[0]["timestamp_semantics"],
        files=[],
        counts={
            "source_rows": len(source_rows),
            "exported_rows": len(bars),
            "rejected_rows": 0,
            "duplicate_rows": 0,
        },
        coverage={"status": "UNKNOWN", "calendar": None},
        quality_report=None,
        requested_period=None,
    )
    manifest["export_status"] = "IN_PROGRESS"
    manifest["derived"] = {
        "kind": "continuous",
        "rule": rule,
        "roll_at": "day_boundary",
        "roll_days": roll_days if rule == CALENDAR else None,
        "back_adjusted": False,
        "source_manifest_sha256": source_hash,
        "contracts": contracts,
        "rolls": rolls,
        "note": (
            "prices are the prices of the contract that traded that day; nothing is "
            "back-adjusted and the source dataset is not modified"
        ),
    }
    write_manifest(out_dir, manifest)
    require_manifest(out_dir)

    groups: dict[tuple[str, str, dt.date], list[Bar]] = defaultdict(list)
    for bar in bars:
        groups[(bar.instrument, bar.contract, day_in_tz(bar.bar_utc_us, tz))].append(bar)
    files: list[dict[str, Any]] = []
    for (part_instrument, part_contract, day), subset in sorted(
        groups.items(), key=lambda item: (item[0][1], item[0][2])
    ):
        rel = partition_path(part_instrument, part_contract, day, "parquet")
        facts = write_bars_parquet(out_dir / BARS_DIR / rel, subset)
        facts.update(
            {
                "path": rel,
                "contract": part_contract,
                "instrument": part_instrument,
                "day": day.isoformat(),
                "timeframe": subset[0].timeframe,
                "format": "parquet",
            }
        )
        files.append(facts)

    manifest["files"] = files
    manifest["counts"]["exported_rows"] = sum(f["rows"] for f in files)
    manifest["counts"]["partitions"] = len(files)
    manifest["export_status"] = COMPLETE
    write_manifest(out_dir, manifest)
    return manifest


__all__ = [
    "CALENDAR",
    "COMPLETE",
    "ROLL_RULES",
    "VOLUME",
    "build_continuous",
    "contract_delivery",
    "contract_order",
]
