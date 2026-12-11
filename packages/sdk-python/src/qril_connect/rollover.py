"""The rollover report: what a continuous series did at each contract change, and whether it holds together.

A continuous series is derived data, and the interesting part is not the bars — it is the seam. At
each roll the series jumps from one contract to another, which is where a research result is silently
destroyed: a roll into an illiquid contract, a day covered by both contracts, or a series that claims
a roll it never performed.

The report reads the manifest `continuous` wrote (`derived.rolls`, `derived.contracts`) and checks it
against the files on disk, so a manifest edited by hand does not pass:

1. **A declared roll must be the roll that happened.** The files decide: if the day after a declared
   roll still holds rows of the old contract, the manifest and the data disagree.
2. **No day may be covered by two contracts.** Two contracts on one day is double counting — a
   volume-weighted return built on it is wrong by construction.
3. **A calendar roll into less volume is reported**, not hidden. It is not an error (the rule says
   "N sessions before expiry", and the market can disagree), but it is exactly the fact a researcher
   must know before trusting the series.
4. **The price gap at the seam is printed.** Not adjusted away — this series is never back-adjusted,
   so the gap is real, and naming it is what makes "never back-adjusted" verifiable instead of a
   slogan.

Nothing is written into the dataset: the report goes to stdout or `--report`.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from collections import defaultdict
from typing import Any

import pyarrow.parquet as pq

from .model import ERROR, FAIL, PASS, SCHEMA_VERSION, UNKNOWN, WARN, Finding, UsageError
from .validators import rules

BARS_DIR = "bars"


def _load_manifest(dataset: pathlib.Path) -> dict[str, Any]:
    path = pathlib.Path(dataset) / "manifest.json"
    if not path.exists():
        raise UsageError(f"{dataset}: no manifest.json — this is not a dataset this tool wrote")
    try:
        loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise UsageError(f"{path}: manifest is not valid JSON") from None
    manifest = loaded
    derived = manifest.get("derived") or {}
    if derived.get("kind") != "continuous":
        raise UsageError(
            f"{dataset}: not a continuous series (manifest derived.kind="
            f"{derived.get('kind')!r}); build one with `qrconnect continuous`"
        )
    return manifest


def _read_bars(dataset: pathlib.Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted((pathlib.Path(dataset) / BARS_DIR).rglob("*.parquet")):
        rows.extend(pq.read_table(path).to_pylist())
    if not rows:
        raise UsageError(f"{dataset}: no bars under {BARS_DIR}/")
    return rows


def _day(utc_us: int, tz: str) -> dt.date:
    from .model import day_in_tz

    day = day_in_tz(utc_us, tz)
    if not isinstance(day, dt.date):  # the model returns Any; this keeps the report typed
        raise UsageError(f"unusable bar timestamp {utc_us}")
    return day


def report(dataset: pathlib.Path, *, tz: str = "America/New_York", max_gap_points: float = 0.0) -> dict[str, Any]:
    """Check the declared rolls against the files and describe each seam."""
    dataset = pathlib.Path(dataset)
    manifest = _load_manifest(dataset)
    derived = manifest["derived"]
    rows = _read_bars(dataset)

    by_day_contract: dict[dt.date, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        by_day_contract[_day(int(row["bar_utc_us"]), tz)][str(row["contract"])].append(row)
    for per_day in by_day_contract.values():
        for contract_bars in per_day.values():
            contract_bars.sort(key=lambda bar: int(bar["bar_utc_us"]))

    days = sorted(by_day_contract)
    declared = list(derived.get("rolls") or [])
    findings: list[Finding] = []

    # ── the manifest against the files ──────────────────────────────────────
    for day in days:
        contracts_today = sorted(by_day_contract[day])
        if len(contracts_today) > 1:
            findings.append(
                Finding(
                    "ROLL_DOUBLE_COVERED_DAY",
                    ERROR,
                    f"two contracts cover {day.isoformat()}: {', '.join(contracts_today)}",
                    day=day.isoformat(),
                    evidence=f"{dataset.name}/bars",
                )
            )

    rolls: list[dict[str, Any]] = []
    for index, roll in enumerate(declared):
        day_text = str(roll.get("day") or "")
        try:
            day = dt.date.fromisoformat(day_text)
        except ValueError:
            findings.append(
                Finding("ROLL_MANIFEST_INCONSISTENT", ERROR, f"declared roll with unusable day {day_text!r}")
            )
            continue
        new_contract = str(roll.get("to") or "")
        old_contract = str(roll.get("from") or (declared[index - 1].get("to") if index else ""))
        covered = by_day_contract.get(day, {})
        if not covered:
            findings.append(
                Finding(
                    "ROLL_MANIFEST_INCONSISTENT",
                    ERROR,
                    f"declared roll on {day_text} but the dataset has no rows that day",
                    day=day_text,
                )
            )
            continue
        if new_contract not in covered:
            findings.append(
                Finding(
                    "ROLL_MANIFEST_INCONSISTENT",
                    ERROR,
                    f"declared roll to {new_contract} on {day_text}, but that day holds "
                    f"{', '.join(sorted(covered))}",
                    day=day_text,
                )
            )
        if old_contract and old_contract in covered and old_contract != new_contract:
            findings.append(
                Finding(
                    "ROLL_MANIFEST_INCONSISTENT",
                    ERROR,
                    f"declared roll {old_contract} -> {new_contract} on {day_text}, but both contracts "
                    "still have rows that day",
                    day=day_text,
                )
            )

        old_bars = covered.get(old_contract, [])
        new_bars = covered.get(new_contract, [])
        previous_close = _last_close_before(by_day_contract, day, old_contract)
        first_close = float(new_bars[0]["close"]) if new_bars else None
        gap = None if previous_close is None or first_close is None else first_close - previous_close
        gap_pct = None
        if gap is not None and previous_close:
            gap_pct = gap / previous_close * 100.0

        # The continuous output only holds the contract that was active that day, so the volumes on
        # the seam come from the manifest; a hand-written series without them falls back to the bars.
        volume_old = roll.get("volume_from")
        volume_new = roll.get("volume_to")
        if volume_old is None:
            volume_old = sum(int(bar["volume"]) for bar in old_bars)
        if volume_new is None:
            volume_new = sum(int(bar["volume"]) for bar in new_bars)
        rolls.append(
            {
                "day": day.isoformat(),
                "from": old_contract or None,
                "to": new_contract,
                "reason": roll.get("reason"),
                "volume_from": volume_old,
                "volume_to": volume_new,
                "gap_points": None if gap is None else round(gap, 4),
                "gap_percent": None if gap_pct is None else round(gap_pct, 4),
            }
        )

        if (
            str(derived.get("rule")) == "calendar"
            and old_contract
            and volume_new is not None
            and volume_old is not None
            and volume_new < volume_old
        ):
            findings.append(
                Finding(
                    "ROLL_INTO_THIN_VOLUME",
                    WARN,
                    f"calendar roll {old_contract} -> {new_contract} on {day_text}: the new contract "
                    f"traded less ({volume_new:,} vs {volume_old:,})",
                    day=day_text,
                    evidence="volume on the roll day",
                )
            )
        if gap is not None and max_gap_points and abs(gap) > max_gap_points:
            findings.append(
                Finding(
                    "ROLL_GAP_LARGE",
                    WARN,
                    f"price gap of {gap:+.4f} across the roll {old_contract} -> {new_contract} on "
                    f"{day_text} exceeds --max-gap-points {max_gap_points}",
                    day=day_text,
                    evidence="unadjusted by design; the seam is real",
                )
            )

    if len({contract for per_day in by_day_contract.values() for contract in per_day}) > 1 and not declared:
        findings.append(
            Finding(
                "ROLL_MANIFEST_INCONSISTENT",
                ERROR,
                "the dataset holds more than one contract but the manifest declares no roll",
            )
        )

    for code in ("ROLL_DOUBLE_COVERED_DAY", "ROLL_MANIFEST_INCONSISTENT", "ROLL_INTO_THIN_VOLUME", "ROLL_GAP_LARGE"):
        rules.describe(code)

    status = _verdict(findings)
    per_contract = {
        contract: {
            "days": len(days_for),
            "rows": sum(len(bars) for bars in days_for.values()),
            "volume": sum(int(bar["volume"]) for bars in days_for.values() for bar in bars),
        }
        for contract, days_for in _contract_days(by_day_contract).items()
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "ruleset_version": rules.RULESET_VERSION,
        "dataset": {
            "path": str(dataset.resolve()),
            "dataset_id": manifest.get("dataset_id"),
            "instrument": (manifest.get("coverage") or {}).get("instrument"),
        },
        "series": {
            "rule": derived.get("rule"),
            "roll_days": derived.get("roll_days"),
            "back_adjusted": bool(derived.get("back_adjusted")),
            "contracts": list(derived.get("contracts") or []),
            "first_day": days[0].isoformat(),
            "last_day": days[-1].isoformat(),
            "days": len(days),
        },
        "summary": {
            "status": status,
            "rolls": len(rolls),
            "contracts": len(per_contract),
            "findings": len(findings),
        },
        "rolls": rolls,
        "contracts": per_contract,
        "findings": [finding.as_dict() for finding in findings],
    }


def _contract_days(
    by_day_contract: dict[dt.date, dict[str, list[dict[str, Any]]]],
) -> dict[str, dict[dt.date, list[dict[str, Any]]]]:
    out: dict[str, dict[dt.date, list[dict[str, Any]]]] = defaultdict(dict)
    for day, per_contract in by_day_contract.items():
        for contract, bars in per_contract.items():
            out[contract][day] = bars
    return dict(out)


def _last_close_before(
    by_day_contract: dict[dt.date, dict[str, list[dict[str, Any]]]],
    day: dt.date,
    contract: str,
) -> float | None:
    """The last close of `contract` before `day` — the other side of the seam."""
    for earlier in sorted((d for d in by_day_contract if d < day), reverse=True):
        bars = by_day_contract[earlier].get(contract)
        if bars:
            return float(bars[-1]["close"])
    return None


def _verdict(findings: list[Finding]) -> str:
    if any(finding.severity == ERROR for finding in findings):
        return FAIL
    if any(finding.severity == WARN for finding in findings):
        return UNKNOWN
    return PASS


def render(result: dict[str, Any]) -> list[str]:
    series = result["series"]
    summary = result["summary"]
    lines = [
        f"dataset   {result['dataset']['path']}  ({result['dataset']['dataset_id']})",
        (
            f"series    {series['rule']} rule, {summary['contracts']} contracts, "
            f"{series['first_day']} .. {series['last_day']} ({series['days']} days), "
            f"back-adjusted: {'yes' if series['back_adjusted'] else 'no'}"
        ),
        f"status    {summary['status']}   {summary['rolls']} roll(s)",
    ]
    if result["rolls"]:
        lines.append("")
        lines.append(f"{'day':<12}{'from':<14}{'to':<14}{'vol from':>10}{'vol to':>10}{'gap':>10}")
        for roll in result["rolls"]:
            gap = "—" if roll["gap_points"] is None else f"{roll['gap_points']:+.2f}"
            lines.append(
                f"{roll['day']:<12}{(roll['from'] or '—'):<14}{roll['to']:<14}"
                f"{roll['volume_from']:>10,}{roll['volume_to']:>10,}{gap:>10}"
            )
    if result["findings"]:
        lines.append("")
        for finding in result["findings"]:
            lines.append(f"{finding['code']:<28}{finding['severity']:<6}{finding['detail']}")
    return lines


__all__ = ["render", "report"]
