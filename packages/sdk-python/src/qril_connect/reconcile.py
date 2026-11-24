"""Reconciliation: the broker's statement against the fills this tool already recorded.

The question this module answers is narrow and testable: *for every fill the statement knows, does
the dataset hold the same fill?* It is not a second importer and it does not repair anything. A
reconciliation that silently corrects a dataset destroys the only property that makes the dataset
worth keeping — that it is what the broker reported.

Four decisions define the output:

1. **A missing fill in the dataset is a failure, not a warning.** The statement is the broker's own
   record; if it lists a fill the dataset does not have, the dataset is incomplete. A fill the
   dataset has and the statement does not is different: statements are routinely exported for a
   window, so that is `UNKNOWN` — unless the operator states the statement is complete for the
   dataset's period (`--complete-statement`), which turns it into a failure too.
2. **An unknown is an outcome, not a pass.** Commission that only one side reports, or a fill time
   that differs beyond the tolerance, leaves the *net* figure unsettled. The verdict is `UNKNOWN`
   and the row is named; it is never rounded into agreement.
3. **Field tolerances are explicit and default to zero.** Prices in futures are tick-quantised, so
   the default is exact; a broker that rounds commissions gets `--commission-tolerance`. Every
   difference records both values and the absolute delta, so a tolerance can be argued with.
4. **Nothing is written into the dataset.** The report is a separate file; the dataset stays as the
   importer wrote it. That is what lets the next reconciliation be a comparison and not a merge.

The dataset's manifest is verified first: comparing numbers against files whose checksums do not
hold would produce a confident answer about the wrong bytes.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import pathlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pyarrow.parquet as pq

from .io_parquet import sha256_file
from .manifest import verify_manifest
from .model import ERROR, FAIL, INFO, PASS, SCHEMA_VERSION, UNKNOWN, WARN, Finding, UsageError
from .validators import rules

# The statement is a third-party export; its headers are not ours. Every alias maps to the
# canonical name the rest of the tool uses. Comparison is case-folded and stripped.
ALIASES: dict[str, tuple[str, ...]] = {
    "account_id": ("account_id", "account", "accountid", "acct", "account number"),
    "execution_id": ("execution_id", "execid", "executionid", "fill_id", "fillid", "execution"),
    "order_id": ("order_id", "orderid", "order", "order number"),
    "instrument": ("instrument", "symbol", "ticker"),
    "contract": ("contract", "contract_name", "expiry", "instrument_full"),
    "side": ("side", "buy/sell", "b/s", "action", "direction"),
    "quantity": ("quantity", "qty", "filled_qty", "filledquantity", "size", "volume"),
    "price": ("price", "avg_price", "average_price", "fill_price", "fillprice", "trade_price"),
    "commission": ("commission", "fees", "fee", "commissions"),
    "utc_us": ("utc_us", "timestamp", "time", "fill_time", "executed_at", "execution_time"),
    "venue": ("venue", "exchange", "market"),
}

DEFAULT_KEY = ("account_id", "execution_id")
PRICE_TOLERANCE = 0.0
QUANTITY_TOLERANCE = 1e-9
TIME_TOLERANCE_US = 1_000_000  # one second: second-resolution statements are common
COMMISSION_TOLERANCE = 0.005


@dataclass
class _Row:
    """One canonical fill from either side, with the line it came from for evidence."""

    values: dict[str, Any]
    origin: str


# ── reading the two sides ────────────────────────────────────────────────────


def _fold(name: str) -> str:
    """Header text without the punctuation brokers disagree about: `Fill Price` == `fill_price`."""
    return "".join(character for character in name.strip().casefold() if character.isalnum() or character == "/")


_FOLDED_ALIASES = {
    _fold(alias): canonical
    for canonical, aliases in ALIASES.items()
    for alias in (canonical, *aliases)
}


def _canonical_header(name: str) -> str | None:
    return _FOLDED_ALIASES.get(_fold(name))


def _map_headers(fieldnames: Iterable[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in fieldnames:
        canonical = _canonical_header(raw)
        if canonical and canonical not in mapping:
            mapping[canonical] = raw
    return mapping


def _text(row: dict[str, str], mapping: dict[str, str], name: str) -> str | None:
    raw = row.get(mapping.get(name, ""))
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def _number(row: dict[str, str], mapping: dict[str, str], name: str, line: int) -> float | None:
    raw = _text(row, mapping, name)
    if raw is None:
        return None
    text = raw.replace(",", "").replace("$", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        value = float(text)
    except ValueError:
        raise UsageError(f"statement line {line}: {name} is not a number: {raw!r}") from None
    return -value if negative else value


def _timestamp(row: dict[str, str], mapping: dict[str, str], tz: str, line: int) -> int | None:
    """`utc_us` is authoritative; ISO text without a zone needs `--tz`, and is never assumed UTC."""
    raw_us = _text(row, mapping, "utc_us")
    if raw_us is None:
        return None
    if raw_us.isdigit():
        value = int(raw_us)
        # A statement that writes milliseconds is common; micros are the canonical unit. A value
        # that is 1000x too small cannot be micros for any date after 1970 (10^15 µs ≈ 2001).
        return value * 1000 if value < 10**14 else value
    text = raw_us.replace("Z", "+00:00")
    for pattern in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            moment = dt.datetime.strptime(text, pattern)
            break
        except ValueError:
            continue
    else:
        try:
            moment = dt.datetime.fromisoformat(text)
        except ValueError:
            raise UsageError(f"statement line {line}: timestamp not understood: {raw_us!r}") from None
    if moment.tzinfo is None:
        from zoneinfo import ZoneInfo

        moment = moment.replace(tzinfo=ZoneInfo(tz))
    return int(moment.timestamp() * 1_000_000)


def _normalise_side(value: str | None) -> str | None:
    if value is None:
        return None
    folded = value.strip().casefold()
    if folded in ("buy", "b", "bot", "bought", "long"):
        return "buy"
    if folded in ("sell", "s", "sold", "short"):
        return "sell"
    return folded


def read_statement(path: pathlib.Path, tz: str = "America/New_York") -> list[_Row]:
    """Read a broker statement into canonical fills. Unknown headers are ignored, not guessed."""
    rows: list[_Row] = []
    with pathlib.Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        mapping = _map_headers(reader.fieldnames or [])
        missing = [name for name in ("account_id", "side", "quantity", "price") if name not in mapping]
        if missing:
            raise UsageError(
                f"{path}: statement is missing {', '.join(missing)}; recognised headers are "
                f"{', '.join(sorted(mapping)) or 'none'}"
            )
        for line, raw in enumerate(reader, start=2):
            values: dict[str, Any] = {
                "account_id": _text(raw, mapping, "account_id"),
                "execution_id": _text(raw, mapping, "execution_id"),
                "order_id": _text(raw, mapping, "order_id"),
                "instrument": (_text(raw, mapping, "instrument") or "").upper() or None,
                "contract": _text(raw, mapping, "contract"),
                "side": _normalise_side(_text(raw, mapping, "side")),
                "quantity": _number(raw, mapping, "quantity", line),
                "price": _number(raw, mapping, "price", line),
                "commission": _number(raw, mapping, "commission", line),
                "utc_us": _timestamp(raw, mapping, tz, line),
                "venue": _text(raw, mapping, "venue"),
            }
            rows.append(_Row(values=values, origin=f"line {line}"))
    return rows


def read_dataset(dataset_dir: pathlib.Path) -> list[_Row]:
    """Read the native fills the dataset holds. Derived files are never reconciled as fills."""
    root = pathlib.Path(dataset_dir) / "executions"
    if not root.is_dir():
        raise UsageError(f"{dataset_dir}: no executions/ directory (was this an execution export?)")
    rows: list[_Row] = []
    for path in sorted(root.rglob("*.parquet")):
        table = pq.read_table(path, columns=None)
        for record in table.to_pylist():
            record["commission"] = record.get("commission")
            rows.append(_Row(values=dict(record), origin=str(path.relative_to(dataset_dir))))
    if not rows:
        raise UsageError(f"{dataset_dir}: executions/ holds no rows")
    return rows


# ── comparing ────────────────────────────────────────────────────────────────


@dataclass
class Difference:
    kind: str
    key: dict[str, Any]
    field: str | None
    dataset_value: Any
    statement_value: Any
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "key": self.key,
            "field": self.field,
            "dataset": self.dataset_value,
            "statement": self.statement_value,
            "detail": self.detail,
        }


def _key_of(row: _Row, key: tuple[str, ...]) -> tuple[str, ...] | None:
    parts = []
    for name in key:
        value = row.values.get(name)
        if value is None or str(value).strip() == "":
            return None
        parts.append(str(value).strip())
    return tuple(parts)


def _index(rows: list[_Row], key: tuple[str, ...], side: str) -> tuple[dict[tuple[str, ...], _Row], list[Difference]]:
    index: dict[tuple[str, ...], _Row] = {}
    duplicates: list[Difference] = []
    for row in rows:
        composite = _key_of(row, key)
        if composite is None:
            raise UsageError(f"{side} row without a usable key ({', '.join(key)}): {row.origin}")
        if composite in index:
            duplicates.append(
                Difference(
                    kind="duplicate_in_statement",
                    key=dict(zip(key, composite, strict=False)),
                    field=None,
                    dataset_value=None,
                    statement_value=row.origin,
                    detail=f"{side} reports the same key twice ({index[composite].origin}, {row.origin})",
                )
            )
            continue
        index[composite] = row
    return index, duplicates


def _close(a: Any, b: Any, tolerance: float) -> bool:
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tolerance


def compare(
    dataset_rows: list[_Row],
    statement_rows: list[_Row],
    *,
    key: tuple[str, ...] = DEFAULT_KEY,
    price_tolerance: float = PRICE_TOLERANCE,
    quantity_tolerance: float = QUANTITY_TOLERANCE,
    time_tolerance_us: int = TIME_TOLERANCE_US,
    commission_tolerance: float = COMMISSION_TOLERANCE,
    complete_statement: bool = False,
) -> dict[str, Any]:
    """Compare by key and classify every disagreement. Returns the report body (no timestamps)."""
    dataset_index, _dataset_dupes = _index(dataset_rows, key, "dataset")
    statement_index, statement_dupes = _index(statement_rows, key, "statement")

    differences: list[Difference] = list(statement_dupes)
    matched = 0

    for composite, statement_row in sorted(statement_index.items()):
        dataset_row = dataset_index.get(composite)
        key_dict = dict(zip(key, composite, strict=False))
        if dataset_row is None:
            differences.append(
                Difference(
                    kind="missing_in_dataset",
                    key=key_dict,
                    field=None,
                    dataset_value=None,
                    statement_value=statement_row.origin,
                    detail="the statement lists this fill and the dataset does not hold it",
                )
            )
            continue

        before = len(differences)
        left, right = dataset_row.values, statement_row.values

        if left.get("side") != right.get("side"):
            differences.append(
                Difference("field_difference", key_dict, "side", left.get("side"), right.get("side"),
                           "opposite side: one of the two fills is not this fill")
            )
        if not _close(left.get("quantity"), right.get("quantity"), quantity_tolerance):
            differences.append(
                Difference("field_difference", key_dict, "quantity", left.get("quantity"),
                           right.get("quantity"), "quantity differs")
            )
        if not _close(left.get("price"), right.get("price"), price_tolerance):
            differences.append(
                Difference("field_difference", key_dict, "price", left.get("price"),
                           right.get("price"), "price differs beyond the price tolerance")
            )
        if left.get("utc_us") is not None and right.get("utc_us") is not None:
            delta = int(left["utc_us"]) - int(right["utc_us"])
            if abs(delta) > time_tolerance_us:
                # Not a field conflict like price: two clocks can disagree without either record
                # being wrong, so the answer is "unsettled", not "failed".
                differences.append(
                    Difference("unknown", key_dict, "utc_us", left.get("utc_us"),
                               right.get("utc_us"), f"fill time differs by {delta / 1_000_000:+.3f} s")
                )
        left_fee, right_fee = left.get("commission"), right.get("commission")
        if (left_fee is None) != (right_fee is None):
            differences.append(
                Difference("unknown", key_dict, "commission", left_fee, right_fee,
                           "one side reports no commission; the net figure cannot be settled")
            )
        elif left_fee is not None and right_fee is not None and not _close(left_fee, right_fee, commission_tolerance):
            differences.append(
                Difference("unknown", key_dict, "commission", left_fee, right_fee,
                           "commission differs beyond the tolerance")
            )

        if len(differences) == before:
            matched += 1

    extras = 0
    for composite, dataset_row in sorted(dataset_index.items()):
        if composite in statement_index:
            continue
        extras += 1
        differences.append(
            Difference(
                kind="missing_in_statement" if not complete_statement else "missing_in_statement_strict",
                key=dict(zip(key, composite, strict=False)),
                field=None,
                dataset_value=dataset_row.origin,
                statement_value=None,
                detail=(
                    "the dataset holds a fill the statement does not list; a statement usually covers "
                    "a window, so this is not a defect unless the statement is complete"
                )
                if not complete_statement
                else "the dataset holds a fill the complete statement does not list",
            )
        )

    findings = _findings(differences)
    status = _verdict(findings, unmatched=extras, complete_statement=complete_statement)
    return {
        "schema_version": SCHEMA_VERSION,
        "ruleset_version": rules.RULESET_VERSION,
        "key": list(key),
        "tolerances": {
            "price": price_tolerance,
            "quantity": quantity_tolerance,
            "time_us": time_tolerance_us,
            "commission": commission_tolerance,
        },
        "complete_statement": complete_statement,
        "summary": {
            "status": status,
            "dataset_rows": len(dataset_rows),
            "statement_rows": len(statement_rows),
            "matched": matched,
            "differences": len(differences),
            "missing_in_dataset": sum(1 for d in differences if d.kind == "missing_in_dataset"),
            "missing_in_statement": extras,
            "duplicates_in_statement": len(statement_dupes),
        },
        "differences": [difference.as_dict() for difference in differences],
        "findings": [finding.as_dict() for finding in findings],
    }


def _findings(differences: list[Difference]) -> list[Finding]:
    findings: list[Finding] = []
    for difference in differences:
        evidence = _evidence(difference)
        if difference.kind == "missing_in_dataset":
            findings.append(
                Finding("RECONCILE_MISSING_FILL", ERROR,
                        f"statement lists a fill the dataset does not hold ({_key_text(difference)})",
                        evidence=evidence)
            )
        elif difference.kind in ("missing_in_statement", "missing_in_statement_strict"):
            strict = difference.kind.endswith("_strict")
            findings.append(
                Finding(
                    "RECONCILE_UNMATCHED_FILL",
                    ERROR if strict else INFO,
                    f"dataset holds a fill the statement does not list ({_key_text(difference)})",
                    evidence=evidence,
                )
            )
        elif difference.kind == "duplicate_in_statement":
            findings.append(
                Finding("RECONCILE_DUPLICATE_STATEMENT_ROW", ERROR, difference.detail, evidence=evidence)
            )
        elif difference.kind == "unknown":
            findings.append(
                Finding("RECONCILE_UNSETTLED", WARN,
                        f"{difference.field}: {difference.detail} ({_key_text(difference)})",
                        evidence=evidence)
            )
        else:
            findings.append(
                Finding("RECONCILE_FIELD_DIFF", ERROR,
                        f"{difference.field}: {difference.detail} ({_key_text(difference)})",
                        evidence=evidence)
            )
    for code in ("RECONCILE_MISSING_FILL", "RECONCILE_UNMATCHED_FILL",
                 "RECONCILE_DUPLICATE_STATEMENT_ROW", "RECONCILE_UNSETTLED", "RECONCILE_FIELD_DIFF"):
        rules.describe(code)  # vocabulary guard: an unregistered code is a contract break
    return findings


def _key_text(difference: Difference) -> str:
    return ", ".join(f"{name}={value}" for name, value in difference.key.items())


def _evidence(difference: Difference) -> str:
    parts = []
    if difference.statement_value is not None and difference.field is None:
        parts.append(f"statement {difference.statement_value}")
    if difference.dataset_value is not None and difference.field is None:
        parts.append(f"dataset {difference.dataset_value}")
    if difference.field is not None:
        parts.append(f"dataset {difference.dataset_value!r} vs statement {difference.statement_value!r}")
    return "; ".join(parts) or "statement and dataset disagree"


def _verdict(findings: list[Finding], *, unmatched: int, complete_statement: bool) -> str:
    if any(finding.severity == ERROR for finding in findings):
        return FAIL
    if unmatched and not complete_statement:
        # The statement did not cover everything the dataset holds, so "every fill agrees" is a
        # statement about a window, not about the dataset. That is an unknown, not a pass.
        return UNKNOWN
    if any(finding.severity == WARN for finding in findings):
        # Not a pass: the net figure is unsettled, and saying so is the point of UNKNOWN.
        return UNKNOWN
    return PASS


# ── command entry point ──────────────────────────────────────────────────────


def reconcile(
    dataset_dir: pathlib.Path,
    statement_path: pathlib.Path,
    *,
    tz: str = "America/New_York",
    key: tuple[str, ...] = DEFAULT_KEY,
    price_tolerance: float = PRICE_TOLERANCE,
    quantity_tolerance: float = QUANTITY_TOLERANCE,
    time_tolerance_us: int = TIME_TOLERANCE_US,
    commission_tolerance: float = COMMISSION_TOLERANCE,
    complete_statement: bool = False,
    report_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Verify the dataset, reconcile it against the statement, optionally write the report."""
    dataset_dir = pathlib.Path(dataset_dir)
    problems = verify_manifest(dataset_dir) if (dataset_dir / "manifest.json").exists() else ["no manifest.json"]
    if problems:
        raise UsageError(
            "the dataset's manifest does not verify, so a comparison would describe the wrong bytes: "
            + "; ".join(problems[:5])
        )

    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    dataset_rows = read_dataset(dataset_dir)
    statement_rows = read_statement(pathlib.Path(statement_path), tz=tz)

    report = compare(
        dataset_rows,
        statement_rows,
        key=key,
        price_tolerance=price_tolerance,
        quantity_tolerance=quantity_tolerance,
        time_tolerance_us=time_tolerance_us,
        commission_tolerance=commission_tolerance,
        complete_statement=complete_statement,
    )
    report["dataset"] = {
        "path": str(dataset_dir.resolve()),
        "dataset_id": manifest.get("dataset_id"),
        "manifest_verified": True,
    }
    report["statement"] = {
        "path": str(pathlib.Path(statement_path).resolve()),
        "sha256": sha256_file(pathlib.Path(statement_path)),
    }
    report["generated_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    if report_path is not None:
        pathlib.Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(report_path).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def render(report: dict[str, Any]) -> list[str]:
    summary = report["summary"]
    lines = [
        f"dataset   {report['dataset']['path']}  ({report['dataset']['dataset_id']})",
        f"statement {report['statement']['path']}",
        f"status    {summary['status']}",
        (
            f"compared  {summary['matched']} matched, {summary['differences']} difference(s) of "
            f"{summary['statement_rows']} statement row(s) / {summary['dataset_rows']} dataset row(s)"
        ),
    ]
    if report["differences"]:
        lines.append("")
        for difference in report["differences"][:50]:
            key = ", ".join(f"{name}={value}" for name, value in difference["key"].items())
            field = f" {difference['field']}" if difference["field"] else ""
            lines.append(f"{difference['kind']:<26}{field:<12}{key}  {difference['detail']}")
        if len(report["differences"]) > 50:
            lines.append(f"… {len(report['differences']) - 50} more in the report file")
    return lines


__all__ = ["compare", "read_dataset", "read_statement", "reconcile", "render"]
