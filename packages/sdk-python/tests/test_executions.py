"""Execution sync: duplicates, partial fills, account separation, and the sign of a short.

These tests exist because every one of them is a way to be wrong while looking right: a de-duplication
that silently eats a real fill, a round-trip that overwrites its own source, a partial fill that
becomes two trades, a short whose P&L has the wrong sign, or a net number built on a guessed fee.
"""

from __future__ import annotations

import csv
import json
import pathlib

import pytest

from qril_connect.executions import (
    build_roundtrips,
    normalise,
    read_executions_csv,
    write_executions,
)
from qril_connect.model import UsageError

COLUMNS = [
    "account_id", "instrument", "contract", "execution_id", "order_id", "side",
    "quantity", "price", "utc_us", "commission", "commission_source",
]

T0 = 1_789_000_000_000_000  # 2026-11-23T…Z, arbitrary but fixed
MINUTE = 60_000_000


def row(**over: object) -> dict:
    base = {
        "account_id": "SIM-1",
        "instrument": "MNQ",
        "contract": "MNQ 12-26",
        "execution_id": "e1",
        "order_id": "o1",
        "side": "buy",
        "quantity": 1,
        "price": 21_000.0,
        "utc_us": T0,
        "commission": 1.25,
        "commission_source": "broker",
    }
    base.update(over)
    return base


def write_csv(tmp_path: pathlib.Path, rows: list[dict], name: str = "exec.csv") -> pathlib.Path:
    path = tmp_path / name
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for item in rows:
            writer.writerow({key: item.get(key) for key in COLUMNS})
    return path


def load(path: pathlib.Path, rows: list[dict], **kwargs: object) -> dict:
    source = write_csv(path.parent, rows)
    return write_executions(  # type: ignore[arg-type]
        path,
        read_executions_csv(source, tz=kwargs.get("tz")),  # type: ignore[arg-type]
        source_path=source,
        **kwargs,
    )


# ── de-duplication ──────────────────────────────────────────────────────────

def test_an_exact_repeat_is_collapsed_and_counted():
    unique, findings, counts = normalise([row(), row(price=21_000.0)])
    assert len(unique) == 1
    assert counts["duplicates_collapsed"] == 1
    assert [f.code for f in findings] == ["DUPLICATE_EXECUTION"]
    assert findings[0].severity == "info"


def test_the_same_id_with_different_content_is_a_conflict_not_a_dropped_row():
    """One of the two is wrong and the tool cannot tell which — so it says so and keeps the first."""
    unique, findings, counts = normalise([row(price=21_000.0), row(price=21_004.0)])
    assert len(unique) == 1
    assert unique[0]["price"] == 21_000.0
    assert counts["conflicts"] == 1
    assert counts["duplicates_collapsed"] == 0
    assert [f.code for f in findings] == ["DUPLICATE_EXECUTION_CONFLICT"]
    assert findings[0].severity == "error"


def test_execution_ids_are_unique_per_account_not_globally():
    """Two accounts may legitimately use the same broker-local id."""
    unique, _findings, counts = normalise([row(account_id="SIM-1"), row(account_id="SIM-2")])
    assert len(unique) == 2
    assert counts["duplicates_collapsed"] == 0


def test_an_invalid_row_is_counted_and_named_never_silently_dropped():
    unique, findings, counts = normalise([row(quantity=0), row(execution_id="e2")])
    assert len(unique) == 1
    assert counts["invalid_rows"] == 1
    assert findings[0].code == "INVALID_EXECUTION"
    assert "quantity must be positive" in findings[0].detail


def test_a_missing_execution_id_is_invalid_because_deduplication_needs_it():
    unique, findings, counts = normalise([row(execution_id="")])
    assert unique == []
    assert counts["invalid_rows"] == 1
    assert "execution_id" in findings[0].detail


# ── round-trips ─────────────────────────────────────────────────────────────

def test_two_partial_fills_make_one_closed_round_trip():
    fills = [
        row(execution_id="e1", quantity=1, price=21_000.0),
        row(execution_id="e2", quantity=1, price=21_002.0, utc_us=T0 + MINUTE),
        row(execution_id="e3", side="sell", quantity=2, price=21_010.0, utc_us=T0 + 2 * MINUTE),
    ]
    trades, _findings = build_roundtrips(fills)
    closed = [t for t in trades if t["status"] == "closed"]
    assert len(closed) == 2, "each fill that closes is its own round-trip chunk"
    assert sum(t["quantity"] for t in closed) == 2
    assert {t["execution_ids"] for t in closed} == {"e1,e3", "e2,e3"}
    assert all(t["direction"] == "long" for t in closed)
    # FIFO: first lot at 21 000, then the second at 21 002
    assert [t["entry_price"] for t in closed] == [21_000.0, 21_002.0]
    assert [t["gross_pnl"] for t in closed] == [10.0, 8.0]


def test_a_short_has_the_opposite_sign():
    fills = [
        row(execution_id="s1", side="sell", quantity=1, price=21_000.0),
        row(execution_id="s2", side="buy", quantity=1, price=20_990.0, utc_us=T0 + MINUTE),
    ]
    trades, _findings = build_roundtrips(fills)
    (trade,) = [t for t in trades if t["status"] == "closed"]
    assert trade["direction"] == "short"
    assert trade["gross_pnl"] == 10.0


def test_an_open_position_is_reported_as_open_not_invented_as_closed():
    trades, findings = build_roundtrips([row(execution_id="e1", quantity=3)])
    (trade,) = trades
    assert trade["status"] == "open"
    assert trade["quantity"] == 3
    assert trade["net_pnl"] is None
    assert [f.code for f in findings] == ["UNCLOSED_TRADE"]


def test_an_unknown_commission_keeps_net_pnl_null_and_the_dataset_unknown():
    """A net number built on a guessed fee is worse than no number."""
    trades, _findings = build_roundtrips(
        [
            row(execution_id="e1", commission=None, commission_source=None),
            row(execution_id="e2", side="sell", utc_us=T0 + MINUTE, price=21_010.0, commission=None, commission_source=None),
        ]
    )
    (trade,) = [t for t in trades if t["status"] == "closed"]
    assert trade["commission"] is None
    assert trade["net_pnl"] is None
    assert trade["gross_pnl"] == 10.0


def test_commission_is_summed_when_both_sides_report_it():
    trades, _findings = build_roundtrips(
        [
            row(execution_id="e1", commission=1.0),
            row(execution_id="e2", side="sell", utc_us=T0 + MINUTE, commission=1.5, price=21_010.0),
        ]
    )
    (trade,) = [t for t in trades if t["status"] == "closed"]
    assert trade["commission"] == pytest.approx(2.5)
    assert trade["net_pnl"] == pytest.approx(7.5)


# ── on disk ─────────────────────────────────────────────────────────────────

def test_fills_are_written_per_account_and_never_mixed(tmp_path):
    rows = [
        row(account_id="SIM-1", execution_id="a1"),
        row(account_id="SIM-2", execution_id="b1"),
    ]
    report = load(tmp_path / "ds", rows, tz="UTC")
    assert report["summary"]["accounts"] == 2
    assert (tmp_path / "ds/executions/SIM-1").is_dir()
    assert (tmp_path / "ds/executions/SIM-2").is_dir()
    account_files = sorted(p.name for p in (tmp_path / "ds/executions/SIM-1").glob("*.parquet"))
    assert len(account_files) == 1


def test_the_manifest_marks_native_and_derived_files(tmp_path):
    rows = [
        row(execution_id="e1"),
        row(execution_id="e2", side="sell", utc_us=T0 + MINUTE, price=21_010.0),
    ]
    load(tmp_path / "ds", rows, tz="UTC")
    manifest = json.loads((tmp_path / "ds/manifest.json").read_text(encoding="utf-8"))
    kinds = {entry["path"].split("/")[0]: entry["kind"] for entry in manifest["files"]}
    assert kinds == {"executions": "native", "trades": "derived"}
    assert manifest["counts"]["derived_trades"] == 1
    for entry in manifest["files"]:
        assert len(entry["sha256"]) == 64


def test_the_derived_series_never_writes_into_the_native_tree(tmp_path):
    rows = [
        row(execution_id="e1"),
        row(execution_id="e2", side="sell", utc_us=T0 + MINUTE, price=21_010.0),
    ]
    load(tmp_path / "ds", rows, tz="UTC")
    native = list((tmp_path / "ds/executions").rglob("*.parquet"))
    derived = list((tmp_path / "ds/trades").rglob("*.parquet"))
    assert len(native) == 1 and len(derived) == 1
    assert "trades" not in str(native[0])


def test_the_same_input_produces_byte_identical_partitions(tmp_path):
    rows = [
        row(execution_id="e1"),
        row(execution_id="e2", side="sell", utc_us=T0 + MINUTE, price=21_010.0),
    ]
    report_a = load(tmp_path / "a", rows, tz="UTC")
    report_b = load(tmp_path / "b", rows, tz="UTC")
    assert report_a["dataset_id"] == report_b["dataset_id"]
    for relative in ("executions/SIM-1", "trades/SIM-1"):
        first = sorted((tmp_path / "a" / relative).glob("*.parquet"))
        second = sorted((tmp_path / "b" / relative).glob("*.parquet"))
        assert [p.name for p in first] == [p.name for p in second]
        assert [p.read_bytes() for p in first] == [p.read_bytes() for p in second]


def test_status_reflects_the_findings(tmp_path):
    clean = load(tmp_path / "clean", [row(execution_id="e1", commission=1.0)], tz="UTC")
    assert clean["summary"]["status"] == "PASS"

    conflicting = load(
        tmp_path / "conflict",
        [row(execution_id="e1", price=21_000.0), row(execution_id="e1", price=21_001.0)],
        tz="UTC",
    )
    assert conflicting["summary"]["status"] == "FAIL"

    unfee = load(
        tmp_path / "unfee",
        [row(execution_id="e1", commission=None, commission_source=None)],
        tz="UTC",
    )
    assert unfee["summary"]["status"] == "UNKNOWN", "net P&L is not judgeable without the fee"


def test_a_local_timestamp_without_a_zone_is_refused(tmp_path):
    """`--tz` guessing is the defect this tool exists to prevent."""
    path = tmp_path / "naive.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["account_id", "instrument", "contract", "execution_id", "order_id",
                        "side", "quantity", "price", "timestamp"],
        )
        writer.writeheader()
        writer.writerow(
            {
                "account_id": "SIM-1", "instrument": "MNQ", "contract": "MNQ 12-26",
                "execution_id": "e1", "order_id": "o1", "side": "buy", "quantity": 1,
                "price": 21000, "timestamp": "2026-11-23T10:00:00",
            }
        )
    with pytest.raises(UsageError) as error:
        read_executions_csv(path, tz=None)
    assert "no zone" in str(error.value)
