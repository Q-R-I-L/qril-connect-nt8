"""Execution and trade sync: fills in, native records on disk, round-trips as derived data.

The rule this module exists to keep: **a fill is never overwritten by a round-trip.** Executions are
written as they were reported, one record per broker fill; round-trips are a second, separate dataset
computed from them. A user who disputes a number can always walk back to the fills.

Two things never happen here:
- A duplicate is not silently dropped. An exact repeat is collapsed **and counted**; the same id with
  different content is a conflict, keeps the first record, and makes the dataset non-`PASS`.
- An unknown commission is not zero. It stays `null`, `net_pnl` stays `null`, and the account is
  reported. A net figure built on a guessed fee is worse than a missing one.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import pathlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .io_parquet import sha256_file
from .manifest import build_manifest, write_manifest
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
    day_in_tz,
)
from .validators import rules

EXECUTION_COLUMNS = (
    "account_id", "instrument", "contract", "execution_id", "order_id", "client_order_id",
    "side", "position_effect", "quantity", "price", "utc_us", "commission",
    "commission_source", "liquidity", "source", "venue", "validation_state",
)

IDENTITY = ("account_id", "execution_id")
CONTENT = ("instrument", "contract", "order_id", "client_order_id", "side", "quantity", "price", "utc_us")


# ── reading ──────────────────────────────────────────────────────────────────

def _opt(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _number(value: str | None, field_name: str, row_no: int) -> float:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise UsageError(f"row {row_no}: {field_name} is not a number: {value!r}") from None
    return number


def _timestamp(row: dict[str, str], tz: str | None, row_no: int) -> int:
    """`utc_us` is authoritative. An ISO `timestamp` without a zone needs `tz` — never assumed."""
    raw_us = _opt(row.get("utc_us"))
    if raw_us:
        try:
            return int(raw_us)
        except ValueError:
            raise UsageError(f"row {row_no}: utc_us is not an integer: {raw_us!r}") from None
    raw = _opt(row.get("timestamp"))
    if not raw:
        raise UsageError(f"row {row_no}: neither utc_us nor timestamp present")
    text = raw.replace("Z", "+00:00")
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        raise UsageError(f"row {row_no}: timestamp not ISO 8601: {raw!r}") from None
    if moment.tzinfo is None:
        if not tz:
            raise UsageError(
                f"row {row_no}: timestamp {raw!r} has no zone; pass --tz (guessing UTC is the defect this tool prevents)"
            )
        from zoneinfo import ZoneInfo

        moment = moment.replace(tzinfo=ZoneInfo(tz))
    return int(moment.timestamp() * 1_000_000)


def read_executions_csv(path: pathlib.Path, tz: str | None = None) -> list[dict[str, Any]]:
    """Read a canonical executions CSV. Rows that cannot be parsed stop the run with a line number."""
    rows: list[dict[str, Any]] = []
    with pathlib.Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = {"account_id", "instrument", "contract", "execution_id", "order_id", "side",
                   "quantity", "price"} - set(reader.fieldnames or [])
        if missing:
            raise UsageError(f"{path}: missing required columns: {', '.join(sorted(missing))}")
        for row_no, raw in enumerate(reader, start=2):
            rows.append(
                {
                    "account_id": (_opt(raw.get("account_id")) or "").strip(),
                    "instrument": (_opt(raw.get("instrument")) or "").strip().upper(),
                    "contract": (_opt(raw.get("contract")) or "").strip(),
                    "execution_id": (_opt(raw.get("execution_id")) or "").strip(),
                    "order_id": (_opt(raw.get("order_id")) or "").strip(),
                    "client_order_id": _opt(raw.get("client_order_id")),
                    "side": (_opt(raw.get("side")) or "").strip().lower(),
                    "position_effect": _opt(raw.get("position_effect")),
                    "quantity": _number(raw.get("quantity"), "quantity", row_no),
                    "price": _number(raw.get("price"), "price", row_no),
                    "utc_us": _timestamp(raw, tz, row_no),
                    "commission": None if _opt(raw.get("commission")) is None
                    else _number(raw.get("commission"), "commission", row_no),
                    "commission_source": _opt(raw.get("commission_source")),
                    "liquidity": _opt(raw.get("liquidity")),
                    "source": _opt(raw.get("source")) or "csv",
                    "venue": _opt(raw.get("venue")),
                    "validation_state": _opt(raw.get("validation_state")) or UNKNOWN,
                }
            )
    return rows


# ── normalising and de-duplicating ───────────────────────────────────────────

def _invalid_reason(row: dict[str, Any]) -> str | None:
    if not row["account_id"]:
        return "account_id is empty"
    if not row["execution_id"]:
        return "execution_id is empty (no deduplication possible)"
    if not row["order_id"]:
        return "order_id is empty"
    if row["side"] not in ("buy", "sell"):
        return f"unknown side {row['side']!r}"
    if not (row["quantity"] > 0):
        return f"quantity must be positive, got {row['quantity']}"
    if not (row["price"] > 0):
        return f"price must be positive, got {row['price']}"
    if row["utc_us"] <= 0:
        return "utc_us must be positive"
    if row["commission"] is not None and not row["commission_source"]:
        return "commission without commission_source"
    return None


def _with_defaults(row: dict[str, Any]) -> dict[str, Any]:
    """Fill the optional keys so a partial dict from JSON or a caller still works.

    Only optional fields are defaulted, and only to `None` (or the literal `unknown` where a string
    is required). Nothing is invented: a missing commission becomes `null`, not `0`.
    """
    out = {
        "client_order_id": None,
        "position_effect": None,
        "commission": None,
        "commission_source": None,
        "liquidity": None,
        "venue": None,
        "validation_state": UNKNOWN,
        "source": "unknown",
        "instrument": None,
        "contract": None,
        "order_id": None,
        "side": None,
        "quantity": 0.0,
        "price": 0.0,
        "utc_us": 0,
    }
    out.update(row)
    return out


def normalise(rows: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Finding], dict[str, Any]]:
    """Validate, de-duplicate, and report what happened. Returns (unique, findings, counts)."""
    unique: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    findings: list[Finding] = []
    counts = {"input_rows": 0, "invalid_rows": 0, "duplicates_collapsed": 0, "conflicts": 0, "written": 0}
    invalid_examples: list[str] = []
    duplicate_by_account: dict[str, int] = {}
    conflict_by_account: dict[str, int] = {}

    for incoming in rows:
        row = _with_defaults(incoming)
        counts["input_rows"] += 1
        reason = _invalid_reason(row)
        if reason is not None:
            counts["invalid_rows"] += 1
            if len(invalid_examples) < 20:
                invalid_examples.append(f"{row['account_id'] or '?'}/{row['execution_id'] or '?'}: {reason}")
            continue
        key = (row["account_id"], row["execution_id"])
        previous = seen.get(key)
        if previous is None:
            seen[key] = row
            unique.append(row)
            continue
        same = all(previous[name] == row[name] for name in CONTENT)
        if same:
            counts["duplicates_collapsed"] += 1
            duplicate_by_account[row["account_id"]] = duplicate_by_account.get(row["account_id"], 0) + 1
        else:
            counts["conflicts"] += 1
            conflict_by_account[row["account_id"]] = conflict_by_account.get(row["account_id"], 0) + 1

    counts["written"] = len(unique)

    if counts["invalid_rows"]:
        findings.append(
            Finding(
                code="INVALID_EXECUTION",
                severity=ERROR,
                detail=f"{counts['invalid_rows']} row(s) were not imported: " + "; ".join(invalid_examples),
                evidence=f"{counts['input_rows']} input rows",
            )
        )
    for account, number in sorted(duplicate_by_account.items()):
        findings.append(
            Finding(
                code="DUPLICATE_EXECUTION",
                severity=INFO,
                detail=f"{number} duplicate fill(s) collapsed by (account, execution_id)",
                instrument=None,
                contract=None,
                evidence=f"account={account}",
            )
        )
    for account, number in sorted(conflict_by_account.items()):
        findings.append(
            Finding(
                code="DUPLICATE_EXECUTION_CONFLICT",
                severity=ERROR,
                detail=f"{number} execution id(s) arrived with different content; the first record was kept",
                evidence=f"account={account}",
            )
        )
    for code in ("INVALID_EXECUTION", "DUPLICATE_EXECUTION", "DUPLICATE_EXECUTION_CONFLICT"):
        rules.describe(code)  # vocabulary guard, same as quality.py

    unique.sort(key=lambda r: (r["account_id"], r["utc_us"], r["execution_id"]))
    return unique, findings, counts


# ── writing ──────────────────────────────────────────────────────────────────

ARROW_SCHEMA = pa.schema(
    [
        ("schema_version", pa.string()),
        ("account_id", pa.string()),
        ("instrument", pa.string()),
        ("contract", pa.string()),
        ("execution_id", pa.string()),
        ("order_id", pa.string()),
        ("client_order_id", pa.string()),
        ("side", pa.string()),
        ("position_effect", pa.string()),
        ("quantity", pa.float64()),
        ("price", pa.float64()),
        ("utc_us", pa.int64()),
        ("commission", pa.float64()),
        ("commission_source", pa.string()),
        ("liquidity", pa.string()),
        ("source", pa.string()),
        ("venue", pa.string()),
        ("validation_state", pa.string()),
    ]
)


def _write_parquet(path: pathlib.Path, rows: list[dict[str, Any]], schema: pa.Schema) -> dict[str, Any]:
    table = pa.Table.from_pylist([{name: row.get(name) for name in schema.names} for row in rows], schema=schema)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd", write_statistics=False)
    return {"rows": table.num_rows, "sha256": sha256_file(path), "bytes": path.stat().st_size}


def write_executions(
    dataset_dir: pathlib.Path,
    rows: list[dict[str, Any]],
    *,
    source_path: pathlib.Path,
    tz: str,
    job_id: str | None = None,
    derive_trades: bool = True,
) -> dict[str, Any]:
    """Write `executions/<account>/<YYYYMMDD>.parquet` plus manifest and quality report.

    With `derive_trades`, the FIFO round-trip series is written under `trades/` in the **same**
    dataset: one auditable unit, two clearly separated file trees. A reader that only trusts native
    records can ignore `trades/` entirely — the manifest marks every file as `native` or `derived`.
    """
    dataset_dir = pathlib.Path(dataset_dir)
    dataset_dir.mkdir(parents=True, exist_ok=True)

    unique, findings, counts = normalise(rows)

    by_partition: dict[tuple[str, dt.date], list[dict[str, Any]]] = {}
    for row in unique:
        day = day_in_tz(row["utc_us"], tz)
        by_partition.setdefault((row["account_id"], day), []).append(row)

    files: list[dict[str, Any]] = []
    accounts: list[str] = sorted({account for account, _day in by_partition})
    for (account, day), day_rows in sorted(by_partition.items(), key=lambda item: (item[0][0], item[0][1])):
        partition_rows = sorted(day_rows, key=lambda r: (r["utc_us"], r["execution_id"]))
        relative = f"executions/{account}/{day.strftime('%Y%m%d')}.parquet"
        stats = _write_parquet(dataset_dir / relative, partition_rows, ARROW_SCHEMA)
        files.append(
            {
                "path": relative,
                "sha256": stats["sha256"],
                "rows": stats["rows"],
                "columns": list(ARROW_SCHEMA.names),
                "min_utc_us": partition_rows[0]["utc_us"],
                "max_utc_us": partition_rows[-1]["utc_us"],
                "account_id": account,
                "kind": "native",
            }
        )

    dataset_id = _dataset_id(source_path, accounts, counts)

    trade_count = 0
    if derive_trades:
        trades, trade_findings = build_roundtrips(unique)
        trade_files = write_trades(dataset_dir, trades, tz=tz, executions_dataset_id=dataset_id)
        for entry in trade_files:
            entry["kind"] = "derived"
        files.extend(trade_files)
        findings.extend(trade_findings)
        trade_count = len(trades)


    # Commission is an account-level fact, not a row-level one: one finding per account, not 500.
    for account in accounts:
        if any(row["commission"] is None for row in unique if row["account_id"] == account):
            missing = sum(1 for row in unique if row["account_id"] == account and row["commission"] is None)
            findings.append(
                Finding(
                    code="MISSING_COMMISSION",
                    severity=WARN,
                    detail=f"{missing} execution(s) carry no commission; net P&L stays null for this account",
                    evidence=f"account={account}",
                )
            )

    status = _verdict(findings)
    summary = {
        "status": status,
        "executions": counts["written"],
        "trades": trade_count,
        "accounts": len(accounts),
        "invalid_rows": counts["invalid_rows"],
        "duplicates_collapsed": counts["duplicates_collapsed"],
        "conflicts": counts["conflicts"],
        "findings_total": len(findings),
    }
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "ruleset_version": rules.RULESET_VERSION,
        "calendar": {"provided": False, "name": None, "timezone": tz},
        "summary": summary,
        "cells": [],
        "findings": [finding.as_dict() for finding in findings],
    }
    (dataset_dir / "quality_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )

    manifest = build_manifest(
        export_job_id=job_id or _job_id(source_path),
        dataset_id=dataset_id,
        source={
            "kind": "csv",
            "path": str(source_path),
            "timezone": tz,
            "source_hash": sha256_file(pathlib.Path(source_path)),
            "source_files": 1,
            "nt8_version": None,
            "provider": None,
        },
        timestamp_semantics="close",
        files=files,
        counts={
            "source_rows": counts["input_rows"],
            "exported_rows": counts["written"],
            "rejected_rows": counts["invalid_rows"],
            "duplicates_collapsed": counts["duplicates_collapsed"],
            "derived_trades": trade_count,
        },
        coverage={
            "accounts": accounts,
            "partitions": len(files),
            "calendar": None,
            "status": status,
        },
        quality_report="quality_report.json",
    )
    write_manifest(dataset_dir, manifest)
    return report


def _verdict(findings: list[Finding]) -> str:
    if any(finding.severity == ERROR for finding in findings):
        return FAIL
    if any(finding.code == "MISSING_COMMISSION" for finding in findings):
        # Not a defect in the data, but net P&L cannot be judged: UNKNOWN, not PASS.
        return UNKNOWN
    return PASS


def _dataset_id(source_path: pathlib.Path, accounts: list[str], counts: dict[str, Any]) -> str:
    parts = [str(source_path.name), sha256_file(pathlib.Path(source_path)), ",".join(accounts), str(counts["written"])]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"exec-{digest}"


def _job_id(source_path: pathlib.Path) -> str:
    return "job-" + hashlib.sha256(str(source_path).encode("utf-8")).hexdigest()[:12]


# ── derived round-trips ──────────────────────────────────────────────────────

TRADE_SCHEMA = pa.schema(
    [
        ("schema_version", pa.string()),
        ("trade_id", pa.string()),
        ("account_id", pa.string()),
        ("instrument", pa.string()),
        ("contract", pa.string()),
        ("direction", pa.string()),
        ("quantity", pa.float64()),
        ("entry_utc_us", pa.int64()),
        ("exit_utc_us", pa.int64()),
        ("entry_price", pa.float64()),
        ("exit_price", pa.float64()),
        ("gross_pnl", pa.float64()),
        ("commission", pa.float64()),
        ("net_pnl", pa.float64()),
        ("status", pa.string()),
        ("execution_ids", pa.string()),
        ("derived_from", pa.string()),
    ]
)


@dataclass
class _Lot:
    quantity: float
    price: float
    utc_us: int
    execution_id: str
    commission: float | None


@dataclass
class _Book:
    """FIFO book per (account, instrument, contract). One direction at a time, like a netting account."""

    lots: list[_Lot] = field(default_factory=list)
    direction: str = ""  # "long" while lots are positive, "short" while negative

    def add(self, lot: _Lot, direction: str) -> None:
        if self.direction and self.direction != direction and self.lots:
            raise UsageError("internal: direction flip must close lots first")
        self.direction = direction
        self.lots.append(lot)


def build_roundtrips(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Finding]]:
    """FIFO round-trips from native fills. Partial fills aggregate; fees stay null if unknown."""
    books: dict[tuple[str, str, str], _Book] = {}
    trades: list[dict[str, Any]] = []
    findings: list[Finding] = []

    ordered = sorted((_with_defaults(r) for r in rows), key=lambda r: (r["account_id"], r["utc_us"], r["execution_id"]))
    for row in ordered:
        key = (row["account_id"], row["instrument"], row["contract"])
        book = books.setdefault(key, _Book())
        side = row["side"]
        remaining = float(row["quantity"])
        fee_per_unit = None if row["commission"] is None else float(row["commission"]) / float(row["quantity"])

        while remaining > 1e-12:
            closes = (side == "sell" and book.direction == "long") or (side == "buy" and book.direction == "short")
            if not closes or not book.lots:
                book.add(
                    _Lot(remaining, float(row["price"]), int(row["utc_us"]), row["execution_id"],
                         None if fee_per_unit is None else fee_per_unit * remaining),
                    "long" if side == "buy" else "short",
                )
                remaining = 0.0
                break

            lot = book.lots[0]
            take = min(remaining, lot.quantity)
            entry_fee = None if lot.commission is None else lot.commission * (take / lot.quantity)
            exit_fee = None if fee_per_unit is None else fee_per_unit * take
            gross = (float(row["price"]) - lot.price) * take
            if book.direction == "short":
                gross = -gross
            commission = None if (entry_fee is None or exit_fee is None) else entry_fee + exit_fee
            trades.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "trade_id": _trade_id(key, row["execution_id"], lot.execution_id, take, int(row["utc_us"])),
                    "account_id": row["account_id"],
                    "instrument": row["instrument"],
                    "contract": row["contract"],
                    "direction": book.direction,
                    "quantity": take,
                    "entry_utc_us": lot.utc_us,
                    "exit_utc_us": int(row["utc_us"]),
                    "entry_price": lot.price,
                    "exit_price": float(row["price"]),
                    "gross_pnl": gross,
                    "commission": commission,
                    "net_pnl": None if commission is None else gross - commission,
                    "status": "closed",
                    "execution_ids": f"{lot.execution_id},{row['execution_id']}",
                    "derived_from": "executions",
                }
            )
            lot.quantity -= take
            lot.commission = None if lot.commission is None else lot.commission - (entry_fee or 0.0)
            remaining -= take
            if lot.quantity <= 1e-12:
                book.lots.pop(0)

    for (account, instrument, contract), book in books.items():
        open_quantity = sum(lot.quantity for lot in book.lots)
        if book.lots:
            trades.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "trade_id": _trade_id((account, instrument, contract), "open", "", open_quantity, book.lots[0].utc_us),
                    "account_id": account,
                    "instrument": instrument,
                    "contract": contract,
                    "direction": book.direction,
                    "quantity": open_quantity,
                    "entry_utc_us": book.lots[0].utc_us,
                    "exit_utc_us": 0,
                    "entry_price": book.lots[0].price,
                    "exit_price": None,
                    "gross_pnl": None,
                    "commission": None,
                    "net_pnl": None,
                    "status": "open",
                    "execution_ids": ",".join(lot.execution_id for lot in book.lots),
                    "derived_from": "executions",
                }
            )
            findings.append(
                Finding(
                    code="UNCLOSED_TRADE",
                    severity=INFO,
                    detail=f"{book.direction} {open_quantity:g} still open at the end of the window",
                    instrument=instrument,
                    contract=contract,
                    evidence=f"account={account}",
                )
            )
    return trades, findings


def _trade_id(key: tuple[str, str, str], exit_id: str, entry_id: str, quantity: float, utc_us: int) -> str:
    parts = [*key, exit_id, entry_id, f"{quantity:g}", str(utc_us)]
    return "trd-" + hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def write_trades(
    dataset_dir: pathlib.Path,
    trades: list[dict[str, Any]],
    *,
    tz: str,
    executions_dataset_id: str,
) -> list[dict[str, Any]]:
    """Write the derived series under `trades/`, never into `executions/`."""
    files: list[dict[str, Any]] = []
    by_partition: dict[tuple[str, dt.date], list[dict[str, Any]]] = {}
    for trade in trades:
        day = day_in_tz(trade["exit_utc_us"] or trade["entry_utc_us"], tz)
        by_partition.setdefault((trade["account_id"], day), []).append(trade)
    for (account, day), day_rows in sorted(by_partition.items(), key=lambda item: (item[0][0], item[0][1])):
        partition = sorted(day_rows, key=lambda t: (t["entry_utc_us"], t["trade_id"]))
        relative = f"trades/{account}/{day.strftime('%Y%m%d')}.parquet"
        stats = _write_parquet(dataset_dir / relative, partition, TRADE_SCHEMA)
        files.append(
            {
                "path": relative,
                "sha256": stats["sha256"],
                "rows": stats["rows"],
                "columns": list(TRADE_SCHEMA.names),
                "derived_from": executions_dataset_id,
            }
        )
    return files


__all__ = [
    "EXECUTION_COLUMNS",
    "build_roundtrips",
    "normalise",
    "read_executions_csv",
    "write_executions",
    "write_trades",
]
