"""Synthetic demo dataset.

Why this exists: a user must be able to see the product work in under a minute, without
NinjaTrader, without a data license, and without trusting a screenshot. The demo dataset
is generated deterministically and contains three deliberate defects — and the validator
must find exactly those three, no more.

Defects (documented in the generated README.md, so nobody has to guess):
  D1  MNQ 12-26  2026-09-17  entire session removed        -> MISSING_DAY
  D2  MNQ 03-27  2026-10-06  25 bars duplicated            -> DUPLICATE_RECORD
  D3  MNQ 12-26  2026-11-02  all bars shifted +3600s       -> TIME_SHIFT_DST
                                                             (fixed-offset stamping
                                                              across the DST change)
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import random
from typing import Any
from zoneinfo import ZoneInfo

from .io_parquet import write_bars_parquet
from .manifest import build_manifest, new_dataset_id, write_manifest
from .model import (
    US_PER_HOUR,
    US_PER_MINUTE,
    Bar,
    Calendar,
    Holiday,
    SessionSegment,
)

DEMO_TZ = "America/New_York"
DEMO_END = dt.date(2026, 11, 6)
DEMO_DAYS = 60
MISSING_DAY = dt.date(2026, 9, 17)
DST_SHIFT_DAY = dt.date(2026, 11, 2)
DUPLICATE_DAY = dt.date(2026, 10, 6)
DUPLICATE_START_HOUR = 14
DUPLICATE_COUNT = 25

DEMO_CALENDAR = Calendar(
    name="DEMO RTH 09:30-16:00 ET (synthetic)",
    timezone=DEMO_TZ,
    segments=[SessionSegment(day_of_week=d, start="09:30", end="16:00") for d in range(0, 5)],
    holidays={
        dt.date(2026, 9, 7): Holiday(kind="closed", name="Labor Day"),
        dt.date(2026, 11, 26): Holiday(kind="closed", name="Thanksgiving"),
    },
    source="synthetic, modelled on a regular cash session; not a CME calendar",
)

CONTRACTS: list[dict[str, Any]] = [
    {"contract": "MNQ 12-26", "instrument": "MNQ", "expiry": "2026-12-18", "base": 21_450.0},
    {"contract": "MNQ 03-27", "instrument": "MNQ", "expiry": "2027-03-19", "base": 21_520.0},
]


def _price_walk(rng: random.Random, base: float, steps: int) -> list[tuple[float, float, float, float, int]]:
    price = base
    out: list[tuple[float, float, float, float, int]] = []
    tick = 0.25
    for _ in range(steps):
        drift = rng.gauss(0, 4.0)
        open_ = round(price / tick) * tick
        close = round((open_ + drift) / tick) * tick
        wick = abs(rng.gauss(0, 3.0))
        high = round((max(open_, close) + wick) / tick) * tick
        low = round((min(open_, close) - wick) / tick) * tick
        volume = max(1, int(abs(rng.gauss(40, 25))))
        out.append((open_, high, low, close, volume))
        price = close
    return out


def build_demo(root: pathlib.Path) -> dict[str, pathlib.Path]:
    """Create the demo datasets under root.

    Three variants, deliberately: a dataset is only trustworthy if you can see what the
    tool says about good data as well as bad.

      with_calendar  defects, plus a session calendar   -> FAIL, three named findings
      no_calendar    the same defects, no calendar      -> FAIL, coverage UNKNOWN
      clean          no defects, with calendar          -> PASS
    """
    root = pathlib.Path(root)
    created: dict[str, pathlib.Path] = {}
    variants = {
        "with_calendar": (True, True),
        "no_calendar": (False, True),
        "clean": (True, False),
    }
    for variant, (include_calendar, defects) in variants.items():
        created[variant] = _build_one(
            root / variant, include_calendar=include_calendar, defects=defects
        )
    _write_readme(root)
    return created


def _build_one(dataset_dir: pathlib.Path, include_calendar: bool, defects: bool = True) -> pathlib.Path:
    dataset_dir = pathlib.Path(dataset_dir)
    bars_dir = dataset_dir / "bars"
    bars_dir.mkdir(parents=True, exist_ok=True)

    start_day = DEMO_END - dt.timedelta(days=DEMO_DAYS)
    days = list(DEMO_CALENDAR.expected_days(start_day, DEMO_END))
    files: list[dict[str, Any]] = []
    total_rows = 0
    dataset_id = new_dataset_id("MNQ", [c["contract"] for c in CONTRACTS])

    for spec in CONTRACTS:
        rng = random.Random(f"{spec['contract']}-{DEMO_END.isoformat()}")
        bars: list[Bar] = []
        for day in days:
            if defects and spec["contract"] == "MNQ 12-26" and day == MISSING_DAY:
                continue
            bounds = DEMO_CALENDAR.session_bounds(day)
            if bounds is None:
                continue
            begin, end = bounds
            steps = max(1, (end - begin) // US_PER_MINUTE)
            prices = _price_walk(rng, spec["base"], steps)
            for index, (o, h, lo, c, v) in enumerate(prices):
                stamp = begin + (index + 1) * US_PER_MINUTE  # close-stamped
                if defects and spec["contract"] == "MNQ 12-26" and day == DST_SHIFT_DAY:
                    stamp += US_PER_HOUR
                bars.append(
                    Bar(
                        instrument=spec["instrument"],
                        contract=spec["contract"],
                        timeframe="1m",
                        timestamp_semantics="close",
                        bar_utc_us=stamp,
                        open=o,
                        high=h,
                        low=lo,
                        close=c,
                        volume=v,
                        is_partial=False,
                        session=DEMO_CALENDAR.name,
                        source="synthetic",
                    )
                )

        if defects and spec["contract"] == "MNQ 03-27":
            picks = [
                b
                for b in bars
                if _local_date(b.bar_utc_us) == DUPLICATE_DAY
                and _local_hour(b.bar_utc_us) == DUPLICATE_START_HOUR
            ][:DUPLICATE_COUNT]
            bars.extend(picks)

        for bar in bars:
            bar.dataset_id = dataset_id
        facts = write_bars_parquet(bars_dir / f"{spec['contract'].replace(' ', '_')}.parquet", bars)
        facts.update({"contract": spec["contract"], "timeframe": "1m", "price_type": None})
        files.append(facts)
        total_rows += facts["rows"]

    if include_calendar:
        (dataset_dir / "calendar.json").write_text(
            json.dumps(DEMO_CALENDAR.to_dict(), indent=2) + "\n", encoding="utf-8"
        )

    # Same generator, same bytes: the demo is content-addressed like a real export, so
    # `qrconnect demo` twice is a bit-identical dataset and CI can assert that.
    manifest = build_manifest(
        export_job_id=f"job-{dataset_id}-demo",
        dataset_id=dataset_id,
        source={
            "kind": "synthetic",
            "path": None,
            "nt8_version": None,
            "provider": None,
            "timezone": DEMO_TZ,
            "source_hash": None,
            "source_files": 0,
        },
        timestamp_semantics="close",
        files=files,
        counts={
            "source_rows": None,
            "exported_rows": total_rows,
            "rejected_rows": 0,
            "duplicate_rows": 25 if defects else 0,
        },
        coverage={
            "status": "UNKNOWN",
            "cells_total": 0,
            "cells_pass": 0,
            "cells_fail": 0,
            "cells_unknown": 0,
            "calendar": DEMO_CALENDAR.name if include_calendar else None,
        },
        requested_period={"start": start_day.isoformat(), "end": DEMO_END.isoformat()},
    )
    write_manifest(dataset_dir, manifest)
    return dataset_dir


def _local_date(us: int) -> dt.date:
    return dt.datetime.fromtimestamp(us / 1_000_000, tz=dt.timezone.utc).astimezone(
        ZoneInfo(DEMO_TZ)
    ).date()


def _local_hour(us: int) -> int:
    return dt.datetime.fromtimestamp(us / 1_000_000, tz=dt.timezone.utc).astimezone(
        ZoneInfo(DEMO_TZ)
    ).hour


def _write_readme(root: pathlib.Path) -> None:
    (root / "README.md").write_text(
        f"""# Synthetic demo dataset

Generated by `qrconnect demo`. No market data is included: every price is a random walk.
Do not use it for research, only to see the tool work.

Two variants of the same {DEMO_DAYS} days of 1-minute bars, two contracts (MNQ 12-26, MNQ 03-27),
one with a session calendar, one without. The difference is the point:

| Dataset | What it demonstrates |
|---|---|
| `with_calendar/` | coverage is *judged*: expected sessions are checked, missing and shifted days FAIL |
| `no_calendar/`  | the same defects, but coverage is *unknown*: completeness is not claimed |
| `clean/`        | no defects, with calendar: the report says PASS |

## Three deliberate defects

| # | Where | Defect | Expected finding |
|---|---|---|---|
| D1 | MNQ 12-26, {MISSING_DAY.isoformat()} | whole session removed | `MISSING_DAY` |
| D2 | MNQ 03-27, {DUPLICATE_DAY.isoformat()} {DUPLICATE_START_HOUR}:00 | {DUPLICATE_COUNT} bars duplicated | `DUPLICATE_RECORD` |
| D3 | MNQ 12-26, {DST_SHIFT_DAY.isoformat()} | every bar shifted +1 h (fixed UTC offset across the DST change) | `TIME_SHIFT_DST` |

`qrconnect validate with_calendar` must report exactly these three error codes and no others.
That equality is a test in this repository (`tests/test_demo.py`), not a promise in a README.
""",
        encoding="utf-8",
    )
