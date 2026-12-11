"""Broker-reported position and account snapshots, as exportable datasets.

A position is not an execution. An execution is a fact that happened; a position is the state of
an account at one moment, and it is only meaningful with that moment attached. This module imports
what a broker or the NT8 account surface *reported* and writes it as a dataset with a manifest,
exactly like the bar and execution exports — one auditable unit per source file.

Two rules decide the shape of everything here:

* **Nothing is derived.** A position reconstructed from fills is a different record and belongs in
  `trades/`. Writing a computed average price here would put a second truth next to the broker's.
* **Nothing is repaired.** A row that disagrees with itself (sign vs. reported direction) is written
  as it came and reported. A row that lacks a required field is refused and counted, because a
  position that silently disappears from the export is worse than a failed export.

The verdict is about the file itself: `PASS` says these rows are internally consistent and the
schema holds. It does not say the set is complete — whether every open position is in the file can
only be judged against the broker, so the report carries `completeness: "unverified"`.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import pathlib
import re
from typing import Any
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from .io_parquet import sha256_file
from .manifest import build_manifest, new_job_id, write_manifest
from .model import (
    ERROR,
    FAIL,
    INFO,
    PASS,
    SCHEMA_VERSION,
    UNKNOWN,
    WARN,
    Finding,
    UsageError,
    utc_us,
)
from .source import delimiter_of
from .validators.rules import RULESET_VERSION, describe

ACCOUNT_VALUES = [
    "cash",
    "realized_pnl",
    "unrealized_pnl",
    "buying_power",
    "margin_used",
    "equity",
    "commission_today",
]

POSITION_ARROW_SCHEMA = pa.schema(
    [
        ("schema_version", pa.string(), False),
        ("account_id", pa.string(), False),
        ("instrument", pa.string(), False),
        ("contract", pa.string(), False),
        ("as_of_utc_us", pa.int64(), False),
        ("quantity", pa.float64(), False),
        ("average_price", pa.float64(), True),
        ("unrealized_pnl", pa.float64(), True),
        ("market_position", pa.string(), True),
        ("source", pa.string(), False),
        ("dataset_id", pa.string(), False),
        ("import_job_id", pa.string(), True),
    ]
)

ACCOUNT_ARROW_SCHEMA = pa.schema(
    [
        ("schema_version", pa.string(), False),
        ("account_id", pa.string(), False),
        ("as_of_utc_us", pa.int64(), False),
        ("provider", pa.string(), False),
        ("is_simulated", pa.bool_(), True),
        ("currency", pa.string(), True),
        ("source", pa.string(), False),
        ("dataset_id", pa.string(), False),
        ("import_job_id", pa.string(), True),
        *[(name, pa.float64(), True) for name in ACCOUNT_VALUES],
    ]
)

POSITION_ALIASES = {
    "account": "account_id",
    "accountid": "account_id",
    "accountname": "account_id",
    "instrument": "instrument",
    "symbol": "instrument",
    "rootsymbol": "instrument",
    "contract": "contract",
    "instrumentfullname": "contract",
    "asof": "as_of",
    "asofutc": "as_of",
    "asofutcus": "as_of_utc_us",
    "timestamp": "as_of",
    "time": "as_of",
    "utc": "as_of",
    "quantity": "quantity",
    "qty": "quantity",
    "netqty": "quantity",
    "position": "quantity",
    "averageprice": "average_price",
    "avgprice": "average_price",
    "avgpx": "average_price",
    "price": "average_price",
    "unrealizedpnl": "unrealized_pnl",
    "unrealisedpnl": "unrealized_pnl",
    "openpnl": "unrealized_pnl",
    "pnl": "unrealized_pnl",
    "marketposition": "market_position",
    "positiontype": "market_position",
    "side": "market_position",
    "direction": "market_position",
    "source": "source",
    "provider": "source",
}

ACCOUNT_ALIASES = {
    "account": "account_id",
    "accountid": "account_id",
    "accountname": "account_id",
    "asof": "as_of",
    "asofutc": "as_of",
    "asofutcus": "as_of_utc_us",
    "timestamp": "as_of",
    "time": "as_of",
    "provider": "provider",
    "broker": "provider",
    "issimulated": "is_simulated",
    "simulated": "is_simulated",
    "issim": "is_simulated",
    "currency": "currency",
    "ccy": "currency",
    "source": "source",
    "cash": "cash",
    "cashvalue": "cash",
    "realizedpnl": "realized_pnl",
    "realisedpnl": "realized_pnl",
    "unrealizedpnl": "unrealized_pnl",
    "unrealisedpnl": "unrealized_pnl",
    "openpnl": "unrealized_pnl",
    "buyingpower": "buying_power",
    "marginused": "margin_used",
    "margin": "margin_used",
    "equity": "equity",
    "netliquidation": "equity",
    "commissiontoday": "commission_today",
    "commission": "commission_today",
}

MARKET_POSITIONS = ("long", "short", "flat", "unknown")

# Timestamp shapes we accept as already absolute. Anything else is local wall-clock time and
# needs an explicit zone — the single most common data defect in futures history is a local
# timestamp silently read as UTC.
_ABSOLUTE_FORMATS = (
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
    "%Y-%m-%d %H:%M:%SZ",
)
_LOCAL_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y%m%d %H%M%S",
    "%Y%m%d%H%M%S",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)


def fold(name: str) -> str:
    """Fold a header to letters and digits only.

    Broker statements spell the same column `Fill Price`, `fill_price` and `FILLPRICE`. Comparing
    folded names is what keeps the one column that carries the price from falling out silently.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _mapped(row: dict[str, Any], aliases: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key is None:
            continue
        target = aliases.get(fold(str(key)))
        if target and target not in out:
            out[target] = value
    return out


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _number(value: Any, field_name: str, row_no: int) -> float | None:
    text = _text(value)
    if text is None:
        return None
    try:
        return float(text.replace(" ", "").replace(",", ""))
    except ValueError:
        raise UsageError(f"row {row_no}: {field_name} is not a number: {value!r}") from None


def _as_of(row: dict[str, Any], tz: str | None, row_no: int) -> int:
    raw_us = _text(row.get("as_of_utc_us"))
    if raw_us is not None:
        try:
            return int(float(raw_us))
        except ValueError:
            pass  # falls through: the column may hold an ISO string despite its name
    raw = _text(row.get("as_of")) or raw_us
    if raw is None:
        raise ValueError("no timestamp (as_of / as_of_utc_us)")
    text = raw.replace("Z", "+0000") if raw.endswith("Z") else raw
    for fmt in _ABSOLUTE_FORMATS:
        try:
            return utc_us(dt.datetime.strptime(text, fmt))
        except ValueError:
            continue
    for fmt in _LOCAL_FORMATS:
        try:
            naive = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if tz is None:
            raise UsageError(
                f"row {row_no}: timestamp {raw!r} carries no zone — pass --tz with the zone "
                "the source recorded it in; assuming UTC would shift the whole snapshot"
            )
        return utc_us(naive.replace(tzinfo=ZoneInfo(tz)))
    raise ValueError(f"unrecognised timestamp {raw!r}")


def _rows(path: pathlib.Path) -> list[dict[str, Any]]:
    """Read the CSV, keeping any surplus fields addressable.

    `csv.DictReader` puts extra cells under the key `None`. Ignoring that key means a row with one
    separator too many — a shifted row — would be written with every value one column to the left.
    The caller sees the surplus count and refuses the row instead.
    """
    path = pathlib.Path(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    if not text:
        return []
    reader = csv.DictReader(text, delimiter=delimiter_of(text[0]))
    out: list[dict[str, Any]] = []
    for row in reader:
        record = {k: v for k, v in row.items() if k is not None}
        surplus = row.get(None)
        record["_surplus"] = len(surplus) if surplus else 0
        out.append(record)
    return out


def _finding(code: str, severity: str, detail: str, **kw: Any) -> Finding:
    describe(code)  # vocabulary guard: an unregistered code is a contract break
    if severity not in (ERROR, WARN, INFO):
        raise ValueError(f"finding {code!r} has an unknown severity {severity!r}")
    return Finding(code=code, severity=severity, detail=detail, **kw)


# ── positions ────────────────────────────────────────────────────────────────


def read_positions_csv(path: pathlib.Path, tz: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row_no, raw in enumerate(_rows(path), start=2):
        mapped = _mapped(raw, POSITION_ALIASES)
        try:
            account = _text(mapped.get("account_id"))
            contract = _text(mapped.get("contract"))
            instrument = _text(mapped.get("instrument")) or (
                contract.split()[0].upper() if contract else None
            )
            quantity = _number(mapped.get("quantity"), "quantity", row_no)
            as_of = _as_of(mapped, tz, row_no)
        except ValueError as exc:
            raise ValueError(f"row {row_no}: {exc}") from None
        rows.append(
            {
                "row_no": row_no,
                "account_id": account,
                "instrument": instrument,
                "contract": contract,
                "as_of_utc_us": as_of,
                "quantity": quantity,
                "average_price": _number(mapped.get("average_price"), "average_price", row_no),
                "unrealized_pnl": _number(mapped.get("unrealized_pnl"), "unrealized_pnl", row_no),
                "market_position": (_text(mapped.get("market_position")) or "")
                .lower()
                .replace("-", "")
                or None,
                "source": _text(mapped.get("source")),
                "_surplus": raw.get("_surplus", 0),
            }
        )
    return rows


def _invalid_position(row: dict[str, Any]) -> str | None:
    """Why this row cannot be written. Required by `position.schema.json`."""
    if row.get("_surplus"):
        return (
            f"row has {row['_surplus']} field(s) more than the header — a shifted row would write "
            "every value one column to the left"
        )
    if not row.get("account_id"):
        return "account_id missing"
    if not row.get("instrument"):
        return "instrument missing and not derivable from contract"
    if not re.fullmatch(r"[A-Z0-9]{1,6}", str(row["instrument"])):
        return f"instrument {row['instrument']!r} is not a 1-6 character root symbol"
    if not row.get("contract"):
        return "contract missing"
    if row.get("quantity") is None:
        return "quantity missing"
    if row.get("market_position") not in (None, *MARKET_POSITIONS):
        return f"market_position {row['market_position']!r} is not one of {', '.join(MARKET_POSITIONS)}"
    return None


def normalise_positions(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[Finding], dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    findings: list[Finding] = []
    rejected: dict[str, list[int]] = {}
    for row in rows:
        reason = _invalid_position(row)
        if reason is not None:
            rejected.setdefault(reason, []).append(row.get("row_no", 0))
            continue
        accepted.append(row)

    for reason, row_numbers in sorted(rejected.items()):
        findings.append(
            _finding(
                "SNAPSHOT_ROW_REJECTED",
                ERROR,
                f"{len(row_numbers)} row(s) refused: {reason}; a refused position is missing from the "
                "export, which is why this is fatal and not a warning",
                evidence=f"source rows {', '.join(str(n) for n in row_numbers[:5])}"
                + ("…" if len(row_numbers) > 5 else ""),
            )
        )

    counts: dict[str, Any] = {
        "input_rows": len(rows),
        "written": 0,
        "rejected_rows": sum(len(v) for v in rejected.values()),
        "duplicates_collapsed": 0,
        "conflicts": 0,
    }

    seen: dict[tuple[str, str, int], dict[str, Any]] = {}
    duplicates: dict[tuple[str, str], list[int]] = {}
    conflicting: set[tuple[str, str]] = set()
    for row in accepted:
        key = (row["account_id"], row["contract"], row["as_of_utc_us"])
        existing = seen.get(key)
        if existing is None:
            seen[key] = row
            continue
        identical = (
            existing["quantity"],
            existing["average_price"],
            existing["market_position"],
        ) == (
            row["quantity"],
            row["average_price"],
            row["market_position"],
        )
        bucket = (row["account_id"], row["contract"])
        if identical:
            counts["duplicates_collapsed"] += 1
            duplicates.setdefault(bucket, []).append(row.get("row_no", 0))
        else:
            counts["conflicts"] += 1
            conflicting.add(bucket)

    for (account, contract), row_numbers in sorted(duplicates.items()):
        findings.append(
            _finding(
                "POSITION_DUPLICATE_SNAPSHOT",
                ERROR,
                f"{len(row_numbers)} duplicate row(s) collapsed for one account/contract/moment",
                instrument=None,
                contract=contract,
                evidence=f"account={account} rows {', '.join(str(n) for n in row_numbers[:5])}",
            )
        )
    for account, contract in sorted(conflicting):
        findings.append(
            _finding(
                "POSITION_DUPLICATE_SNAPSHOT",
                ERROR,
                "two rows share account/contract/moment but disagree; the later one was kept and "
                "the earlier one is lost — one of them is not a snapshot",
                contract=contract,
                evidence=f"account={account}",
            )
        )

    unique = sorted(
        seen.values(), key=lambda r: (r["account_id"], r["as_of_utc_us"], r["contract"])
    )
    counts["written"] = len(unique)

    for row in unique:
        direction = row.get("market_position")
        quantity = row["quantity"]
        sign = "long" if quantity > 0 else "short" if quantity < 0 else "flat"
        if direction in ("long", "short", "flat") and direction != sign:
            findings.append(
                _finding(
                    "POSITION_SIGN_CONFLICT",
                    ERROR,
                    f"reported direction {direction!r} contradicts the sign of quantity {quantity:g}",
                    contract=row["contract"],
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']}",
                )
            )
        if quantity == 0 and row.get("average_price") is not None:
            findings.append(
                _finding(
                    "POSITION_FLAT_WITH_PRICE",
                    WARN,
                    "flat position carries a price; the schema wants null there, so the source is "
                    "quoting a stale average",
                    contract=row["contract"],
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']} average_price={row['average_price']:g}",
                )
            )
        if row["as_of_utc_us"] > _now_us() + 5 * 60 * 1_000_000:
            findings.append(
                _finding(
                    "SNAPSHOT_IN_FUTURE",
                    ERROR,
                    "snapshot timestamp lies more than five minutes in the future; a wrong zone or a "
                    "clock skew, either way the moment is not the moment",
                    contract=row["contract"],
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']}",
                )
            )
    return unique, findings, counts


def write_positions(
    dataset_dir: pathlib.Path,
    rows: list[dict[str, Any]],
    *,
    source_path: pathlib.Path,
    tz: str | None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Write `positions/<account>/<YYYYMMDD>.parquet` plus manifest and quality report."""
    dataset_dir = pathlib.Path(dataset_dir)
    dataset_dir.mkdir(parents=True, exist_ok=True)
    unique, findings, counts = normalise_positions(rows)
    job = job_id or new_job_id()

    by_partition: dict[tuple[str, dt.date], list[dict[str, Any]]] = {}
    for row in unique:
        day = day_label(row["as_of_utc_us"], tz)
        by_partition.setdefault((row["account_id"], day), []).append(row)

    accounts = sorted({account for account, _day in by_partition})
    dataset_id = _dataset_id("pos", source_path, accounts, counts["written"])
    files: list[dict[str, Any]] = []
    for (account, day), day_rows in sorted(
        by_partition.items(), key=lambda item: (item[0][0], item[0][1])
    ):
        partition_rows = sorted(day_rows, key=lambda r: (r["as_of_utc_us"], r["contract"]))
        for row in partition_rows:
            row["schema_version"] = SCHEMA_VERSION
            row["dataset_id"] = dataset_id
            row["import_job_id"] = job
        relative = f"positions/{account}/{day.strftime('%Y%m%d')}.parquet"
        stats = _write_parquet(dataset_dir / relative, partition_rows, POSITION_ARROW_SCHEMA)
        files.append(
            {
                "path": relative,
                "sha256": stats["sha256"],
                "rows": stats["rows"],
                "columns": list(POSITION_ARROW_SCHEMA.names),
                "min_utc_us": partition_rows[0]["as_of_utc_us"],
                "max_utc_us": partition_rows[-1]["as_of_utc_us"],
                "account_id": account,
                "kind": "native",
            }
        )

    status = _verdict(findings)
    summary = {
        "status": status,
        "positions": counts["written"],
        "accounts": len(accounts),
        "invalid_rows": counts["rejected_rows"],
        "duplicates_collapsed": counts["duplicates_collapsed"],
        "conflicts": counts["conflicts"],
        "findings_total": len(findings),
        "completeness": "unverified",
    }
    report = _report(dataset_id, job, summary, findings, tz)
    (dataset_dir / "quality_report.json").write_text(json_text(report), encoding="utf-8")
    manifest = build_manifest(
        export_job_id=job,
        dataset_id=dataset_id,
        source=_source(source_path, tz),
        timestamp_semantics="point_in_time",
        files=files,
        counts={
            "source_rows": counts["input_rows"],
            "exported_rows": counts["written"],
            "rejected_rows": counts["rejected_rows"],
            "duplicates_collapsed": counts["duplicates_collapsed"],
        },
        coverage={
            "accounts": accounts,
            "partitions": len(files),
            "calendar": None,
            "status": status,
            "completeness": "unverified",
        },
        quality_report="quality_report.json",
    )
    write_manifest(dataset_dir, manifest)
    return report


# ── accounts ─────────────────────────────────────────────────────────────────


def read_accounts_csv(path: pathlib.Path, tz: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row_no, raw in enumerate(_rows(path), start=2):
        mapped = _mapped(raw, ACCOUNT_ALIASES)
        try:
            account = _text(mapped.get("account_id"))
            as_of = _as_of(mapped, tz, row_no)
        except ValueError as exc:
            raise ValueError(f"row {row_no}: {exc}") from None
        # A measure the source does not have stays absent; a measure it has but leaves empty is null.
        # Collapsing both into 0 would invent a buying power of zero.
        values = {
            name: _number(mapped.get(name), name, row_no)
            for name in ACCOUNT_VALUES
            if name in mapped
        }
        rows.append(
            {
                "row_no": row_no,
                "account_id": account,
                "as_of_utc_us": as_of,
                "provider": _text(mapped.get("provider")),
                "is_simulated": _boolean(mapped.get("is_simulated")),
                "currency": (_text(mapped.get("currency")) or "").upper() or None,
                "source": _text(mapped.get("source")) or _text(mapped.get("provider")),
                "values": values,
                "_surplus": raw.get("_surplus", 0),
            }
        )
    return rows


def _boolean(value: Any) -> bool | None:
    text = _text(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("1", "true", "yes", "y", "sim", "simulated"):
        return True
    if lowered in ("0", "false", "no", "n", "live", "real"):
        return False
    raise UsageError(f"is_simulated is not a boolean: {value!r}")


def _invalid_account(row: dict[str, Any]) -> str | None:
    if row.get("_surplus"):
        return f"row has {row['_surplus']} field(s) more than the header (shifted row)"
    if not row.get("account_id"):
        return "account_id missing"
    if not row.get("provider"):
        return "provider missing (the schema does not allow guessing who reported the numbers)"
    currency = row.get("currency")
    if currency is not None and not re.fullmatch(r"[A-Z]{3}", currency):
        return f"currency {currency!r} is not a three-letter code"
    return None


def normalise_accounts(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[Finding], dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    findings: list[Finding] = []
    rejected: dict[str, list[int]] = {}
    for row in rows:
        reason = _invalid_account(row)
        if reason is not None:
            rejected.setdefault(reason, []).append(row.get("row_no", 0))
            continue
        accepted.append(row)

    for reason, row_numbers in sorted(rejected.items()):
        findings.append(
            _finding(
                "SNAPSHOT_ROW_REJECTED",
                ERROR,
                f"{len(row_numbers)} row(s) refused: {reason}",
                evidence=f"source rows {', '.join(str(n) for n in row_numbers[:5])}"
                + ("…" if len(row_numbers) > 5 else ""),
            )
        )

    counts: dict[str, Any] = {
        "input_rows": len(rows),
        "written": 0,
        "rejected_rows": sum(len(v) for v in rejected.values()),
        "duplicates_collapsed": 0,
        "conflicts": 0,
    }

    seen: dict[tuple[str, int], dict[str, Any]] = {}
    duplicates: dict[str, list[int]] = {}
    conflicting: set[str] = set()
    for row in accepted:
        key = (row["account_id"], row["as_of_utc_us"])
        existing = seen.get(key)
        if existing is None:
            seen[key] = row
            continue
        if existing["values"] == row["values"]:
            counts["duplicates_collapsed"] += 1
            duplicates.setdefault(row["account_id"], []).append(row.get("row_no", 0))
        else:
            counts["conflicts"] += 1
            conflicting.add(row["account_id"])

    for account, row_numbers in sorted(duplicates.items()):
        findings.append(
            _finding(
                "SNAPSHOT_DUPLICATE",
                ERROR,
                f"{len(row_numbers)} duplicate row(s) collapsed for one account and moment",
                evidence=f"account={account} rows {', '.join(str(n) for n in row_numbers[:5])}",
            )
        )
    for account in sorted(conflicting):
        findings.append(
            _finding(
                "SNAPSHOT_DUPLICATE",
                ERROR,
                "two rows share account and moment but carry different values; the later one was kept",
                evidence=f"account={account}",
            )
        )

    unique = sorted(seen.values(), key=lambda r: (r["account_id"], r["as_of_utc_us"]))
    counts["written"] = len(unique)

    for row in unique:
        if not row["values"]:
            findings.append(
                _finding(
                    "ACCOUNT_VALUES_EMPTY",
                    WARN,
                    "the snapshot carries no account measure at all; nothing about this account can be judged",
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']} provider={row['provider']}",
                )
            )
        if row.get("is_simulated") is None:
            findings.append(
                _finding(
                    "ACCOUNT_MODE_UNKNOWN",
                    INFO,
                    "the source does not say whether this is a simulation account; treat as live",
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']}",
                )
            )
        if row["as_of_utc_us"] > _now_us() + 5 * 60 * 1_000_000:
            findings.append(
                _finding(
                    "SNAPSHOT_IN_FUTURE",
                    ERROR,
                    "snapshot timestamp lies more than five minutes in the future",
                    utc_us=row["as_of_utc_us"],
                    evidence=f"account={row['account_id']}",
                )
            )
    return unique, findings, counts


def write_accounts(
    dataset_dir: pathlib.Path,
    rows: list[dict[str, Any]],
    *,
    source_path: pathlib.Path,
    tz: str | None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Write `accounts/<account>/<YYYYMMDD>.parquet` plus manifest and quality report."""
    dataset_dir = pathlib.Path(dataset_dir)
    dataset_dir.mkdir(parents=True, exist_ok=True)
    unique, findings, counts = normalise_accounts(rows)
    job = job_id or new_job_id()

    by_partition: dict[tuple[str, dt.date], list[dict[str, Any]]] = {}
    for row in unique:
        day = day_label(row["as_of_utc_us"], tz)
        by_partition.setdefault((row["account_id"], day), []).append(row)

    accounts = sorted({account for account, _day in by_partition})
    dataset_id = _dataset_id("acc", source_path, accounts, counts["written"])
    files: list[dict[str, Any]] = []
    for (account, day), day_rows in sorted(
        by_partition.items(), key=lambda item: (item[0][0], item[0][1])
    ):
        partition_rows = sorted(day_rows, key=lambda r: r["as_of_utc_us"])
        for row in partition_rows:
            flat = dict(row["values"])
            flat.update(
                {
                    "schema_version": SCHEMA_VERSION,
                    "account_id": row["account_id"],
                    "as_of_utc_us": row["as_of_utc_us"],
                    "provider": row["provider"],
                    "is_simulated": row["is_simulated"],
                    "currency": row["currency"],
                    "source": row["source"],
                    "dataset_id": dataset_id,
                    "import_job_id": job,
                }
            )
            row["flat"] = flat
        relative = f"accounts/{account}/{day.strftime('%Y%m%d')}.parquet"
        stats = _write_parquet(
            dataset_dir / relative, [r["flat"] for r in partition_rows], ACCOUNT_ARROW_SCHEMA
        )
        files.append(
            {
                "path": relative,
                "sha256": stats["sha256"],
                "rows": stats["rows"],
                "columns": list(ACCOUNT_ARROW_SCHEMA.names),
                "min_utc_us": partition_rows[0]["as_of_utc_us"],
                "max_utc_us": partition_rows[-1]["as_of_utc_us"],
                "account_id": account,
                "kind": "native",
            }
        )

    status = _verdict(findings)
    summary = {
        "status": status,
        "snapshots": counts["written"],
        "accounts": len(accounts),
        "invalid_rows": counts["rejected_rows"],
        "duplicates_collapsed": counts["duplicates_collapsed"],
        "conflicts": counts["conflicts"],
        "findings_total": len(findings),
        "completeness": "unverified",
    }
    report = _report(dataset_id, job, summary, findings, tz)
    (dataset_dir / "quality_report.json").write_text(json_text(report), encoding="utf-8")
    manifest = build_manifest(
        export_job_id=job,
        dataset_id=dataset_id,
        source=_source(source_path, tz),
        timestamp_semantics="point_in_time",
        files=files,
        counts={
            "source_rows": counts["input_rows"],
            "exported_rows": counts["written"],
            "rejected_rows": counts["rejected_rows"],
            "duplicates_collapsed": counts["duplicates_collapsed"],
        },
        coverage={
            "accounts": accounts,
            "partitions": len(files),
            "calendar": None,
            "status": status,
            "completeness": "unverified",
        },
        quality_report="quality_report.json",
    )
    write_manifest(dataset_dir, manifest)
    return report


# ── shared ───────────────────────────────────────────────────────────────────


def _now_us() -> int:
    return utc_us(dt.datetime.now(dt.timezone.utc))


def day_label(instant_us: int, tz: str | None) -> dt.date:
    zone = ZoneInfo(tz) if tz else dt.timezone.utc
    return dt.datetime.fromtimestamp(instant_us / 1_000_000, tz=zone).date()


def _write_parquet(
    path: pathlib.Path, rows: list[dict[str, Any]], schema: pa.Schema
) -> dict[str, Any]:
    table = pa.Table.from_pylist(
        [{name: row.get(name) for name in schema.names} for row in rows], schema=schema
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd", write_statistics=False)
    return {"rows": table.num_rows, "sha256": sha256_file(path)}


def _dataset_id(prefix: str, source_path: pathlib.Path, accounts: list[str], rows: int) -> str:
    parts = [
        str(source_path.name),
        sha256_file(pathlib.Path(source_path)),
        ",".join(accounts),
        str(rows),
    ]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def _source(source_path: pathlib.Path, tz: str | None) -> dict[str, Any]:
    return {
        "kind": "csv",
        "path": str(source_path),
        "timezone": tz,
        "source_hash": sha256_file(pathlib.Path(source_path)),
        "source_files": 1,
        "nt8_version": None,
        "provider": None,
    }


def _verdict(findings: list[Finding]) -> str:
    if any(finding.severity == ERROR for finding in findings):
        return FAIL
    if any(finding.code == "ACCOUNT_VALUES_EMPTY" for finding in findings):
        # Nothing failed, but no value exists to judge: UNKNOWN, never PASS.
        return UNKNOWN
    return PASS


def _report(
    dataset_id: str, job: str, summary: dict[str, Any], findings: list[Finding], tz: str | None
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "import_job_id": job,
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "ruleset_version": RULESET_VERSION,
        "scope": "internal_consistency",
        "calendar": {"provided": False, "name": None, "timezone": tz},
        "summary": summary,
        "cells": [],
        "findings": [finding.as_dict() for finding in findings],
    }


def json_text(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"
