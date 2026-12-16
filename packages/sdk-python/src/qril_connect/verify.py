"""Reference comparison.

The only way to prove an export is right is to compare it with a second, independent
export of the same period. NinjaTrader can produce that reference itself (Historical Data
Manager -> Export), so every user can run this check on their own machine — no shared
market data required.

Classification is explicit; nothing is "close enough" silently. A dataset holding several
contracts is compared contract by contract, because two contracts share timestamps but not
prices — matching purely on time would compare the wrong series.
"""

from __future__ import annotations

import csv
import datetime as dt
import pathlib
from collections import Counter, defaultdict
from typing import Any
from zoneinfo import ZoneInfo

from .io_parquet import read_bars_parquet_dir
from .model import FAIL, PASS, UNKNOWN, US_PER_HOUR, US_PER_MINUTE, utc_us

MISSING_BAR = "MISSING_BAR"
EXTRA_BAR = "EXTRA_BAR"
PRICE_DIFF = "PRICE_DIFF"
VOLUME_DIFF = "VOLUME_DIFF"
TIME_SHIFT = "TIME_SHIFT"

TIME_FORMATS = (
    "%Y%m%d%H%M%S",
    "%Y%m%d %H%M%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)

ALIASES = {
    "time": "time",
    "timestamp": "time",
    "date/time": "time",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "last": "close",
    "volume": "volume",
    "vol": "volume",
    "instrument": "contract",
    "contract": "contract",
}

CANDIDATE_OFFSETS = [
    0,
    US_PER_HOUR,
    -US_PER_HOUR,
    30 * US_PER_MINUTE,
    -30 * US_PER_MINUTE,
    5 * US_PER_HOUR,
    -5 * US_PER_HOUR,
]


def _parse_time(raw: str, tz: str) -> int:
    text = raw.strip().replace("T", " ").replace("Z", "")
    for fmt in TIME_FORMATS:
        try:
            naive = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return utc_us(naive.replace(tzinfo=ZoneInfo(tz)))
    raise ValueError(f"unrecognised timestamp: {raw!r} (expected e.g. 2026-09-17 09:30:00)")


def load_reference_csv(path: pathlib.Path, tz: str) -> list[dict[str, Any]]:
    """Read a NinjaTrader-style export (semicolon or comma, local times).

    NinjaTrader's Historical Data Manager writes a headerless file:
    ``20261210 230100;open;high;low;close;volume``. A headed file (Time;Open;...)
    is accepted too; without a recognised header the columns are read positionally.
    """
    path = pathlib.Path(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    sample = lines[0]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    first_cells = next(csv.reader([sample], delimiter=delimiter))
    has_header = any(cell.strip().lower() in ALIASES for cell in first_cells)
    rows: list[dict[str, Any]] = []
    if has_header:
        reader = csv.DictReader(lines, delimiter=delimiter)
        for raw in reader:
            mapped: dict[str, Any] = {}
            for key, value in raw.items():
                if key is None:
                    continue
                target = ALIASES.get(key.strip().lower())
                if target:
                    mapped[target] = value
            row = _reference_row(mapped, tz)
            if row is not None:
                rows.append(row)
        return rows
    positional = ("time", "open", "high", "low", "close", "volume")
    for cells in csv.reader(lines, delimiter=delimiter):
        if not cells or not any(cell.strip() for cell in cells):
            continue
        mapped = {positional[i]: cells[i] for i in range(min(len(cells), len(positional)))}
        row = _reference_row(mapped, tz)
        if row is not None:
            rows.append(row)
    return rows


def _reference_row(mapped: dict[str, Any], tz: str) -> dict[str, Any] | None:
    if "time" not in mapped:
        return None
    return {
        "utc_us": _parse_time(mapped["time"], tz),
        "open": float(mapped.get("open") or 0),
        "high": float(mapped.get("high") or 0),
        "low": float(mapped.get("low") or 0),
        "close": float(mapped.get("close") or 0),
        "volume": int(float(mapped.get("volume") or 0)),
        "contract": (mapped.get("contract") or "").strip() or None,
    }


def compare(
    dataset_dir: pathlib.Path,
    reference: list[dict[str, Any]],
    *,
    contract: str | None = None,
    tolerance: float = 1e-9,
    volume_tolerance: int = 0,
) -> dict[str, Any]:
    rows = read_bars_parquet_dir(pathlib.Path(dataset_dir) / "bars")
    if not reference:
        return {
            "status": UNKNOWN,
            "reason": "reference contained no rows",
            "findings": [],
            "summary": {},
        }

    by_contract: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_contract[row["contract"]].append(row)

    named = {r["contract"] for r in reference if r.get("contract")}
    candidates = [contract] if contract else sorted(by_contract)
    if named and contract is None:
        candidates = [c for c in sorted(by_contract) if c in named] or candidates

    best: dict[str, Any] | None = None
    for candidate in candidates:
        result = _compare_one(
            by_contract.get(candidate, []),
            [r for r in reference if not r.get("contract") or r.get("contract") == candidate],
            tolerance=tolerance,
            volume_tolerance=volume_tolerance,
        )
        result["contract"] = candidate
        if best is None or (result["price_agreements"], result["matched_rows"]) > (
            best["price_agreements"],
            best["matched_rows"],
        ):
            best = result
    assert best is not None
    best["dataset_rows"] = len(rows)
    return best


def _compare_one(
    ours_rows: list[dict[str, Any]],
    reference: list[dict[str, Any]],
    *,
    tolerance: float,
    volume_tolerance: int,
) -> dict[str, Any]:
    ours = {row["bar_utc_us"]: row for row in ours_rows}
    scores = {off: sum(1 for r in reference if (r["utc_us"] + off) in ours) for off in CANDIDATE_OFFSETS}
    best_offset = max(scores, key=lambda off: scores[off])
    best_rate = scores[best_offset] / len(reference) if reference else 0.0

    findings: list[dict[str, Any]] = []
    matched: set[int] = set()
    counter: Counter[str] = Counter()
    price_agreements = 0

    for ref in reference:
        target = ref["utc_us"] + best_offset
        bar = ours.get(target)
        if bar is None:
            counter[MISSING_BAR] += 1
            if counter[MISSING_BAR] <= 5:
                findings.append(
                    {
                        "code": MISSING_BAR,
                        "severity": "error",
                        "detail": f"reference has a bar the dataset lacks at {_iso(target)}",
                        "utc_us": target,
                        "evidence": f"reference utc_us={ref['utc_us']} offset={best_offset}",
                    }
                )
            continue
        matched.add(target)
        prices_equal = True
        for field in ("open", "high", "low", "close"):
            if abs(float(bar[field]) - float(ref[field])) > tolerance:
                prices_equal = False
                counter[PRICE_DIFF] += 1
                if counter[PRICE_DIFF] <= 5:
                    findings.append(
                        {
                            "code": PRICE_DIFF,
                            "severity": "error",
                            "detail": f"{field} differs: dataset {bar[field]}, reference {ref[field]}",
                            "utc_us": target,
                            "evidence": f"contract={bar['contract']}",
                        }
                    )
                break
        if prices_equal:
            price_agreements += 1
        if abs(int(bar["volume"]) - int(ref["volume"])) > volume_tolerance:
            counter[VOLUME_DIFF] += 1
            if counter[VOLUME_DIFF] <= 5:
                findings.append(
                    {
                        "code": VOLUME_DIFF,
                        "severity": "warn",
                        "detail": f"volume differs: dataset {bar['volume']}, reference {ref['volume']}",
                        "utc_us": target,
                    }
                )

    extra = sum(1 for stamp in ours if stamp not in matched)
    if extra:
        counter[EXTRA_BAR] += extra

    if best_offset != 0 and best_rate >= 0.5:
        findings.insert(
            0,
            {
                "code": TIME_SHIFT,
                "severity": "error",
                "detail": (
                    f"the dataset matches the reference only when shifted by {best_offset // US_PER_MINUTE} min "
                    f"({best_rate:.0%} of rows) — timestamps were probably stamped in the wrong zone"
                ),
                "utc_us": None,
                "evidence": "pass --tz with the zone NinjaTrader was set to",
            },
        )

    hard = counter[MISSING_BAR] + counter[PRICE_DIFF] + counter[EXTRA_BAR] + (1 if best_offset else 0)
    status = FAIL if hard else (UNKNOWN if counter[VOLUME_DIFF] else PASS)
    stamps = sorted(r["utc_us"] for r in reference)
    return {
        "status": status,
        "reference_rows": len(reference),
        "reference_period": {"start": _iso(stamps[0]), "end": _iso(stamps[-1])} if stamps else None,
        "matched_rows": len(matched),
        "price_agreements": price_agreements,
        "best_offset_minutes": best_offset // US_PER_MINUTE,
        "match_rate": round(best_rate, 4),
        "summary": dict(counter),
        "findings": findings,
    }


def _iso(us: int) -> str:
    return dt.datetime.fromtimestamp(us / 1_000_000, tz=dt.timezone.utc).isoformat()
