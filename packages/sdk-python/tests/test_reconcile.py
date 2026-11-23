"""Reconciliation: a comparison that refuses to agree when it cannot.

Every test here is a way a reconciliation can look successful while being useless: treating a
missing fill as information, turning a rounded commission into agreement, comparing against files
whose checksums no longer hold, or matching statement headers by guesswork.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import pathlib
from zoneinfo import ZoneInfo

import pytest

from qril_connect import cli
from qril_connect import reconcile as rec
from qril_connect.executions import read_executions_csv, write_executions
from qril_connect.model import UsageError

T0 = 1_789_000_000_000_000
MINUTE = 60_000_000

DATASET_COLUMNS = [
    "account_id", "instrument", "contract", "execution_id", "order_id", "side",
    "quantity", "price", "utc_us", "commission", "commission_source",
]

# A broker statement, as brokers write them: their own headers, their own time format.
STATEMENT_COLUMNS = ["Account", "Symbol", "B/S", "Qty", "Fill Price", "Commission", "ExecID", "Time"]


def fill(**over: object) -> dict:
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


def dataset(tmp_path: pathlib.Path, rows: list[dict], name: str = "exec") -> pathlib.Path:
    source = tmp_path / f"{name}.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=DATASET_COLUMNS)
        writer.writeheader()
        for item in rows:
            writer.writerow({key: item.get(key) for key in DATASET_COLUMNS})
    out = tmp_path / name
    write_executions(out, read_executions_csv(source, tz="UTC"), source_path=source, tz="UTC")
    return out


def statement(tmp_path: pathlib.Path, rows: list[dict], name: str = "statement.csv") -> pathlib.Path:
    path = tmp_path / name
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=STATEMENT_COLUMNS)
        writer.writeheader()
        for item in rows:
            writer.writerow({key: item.get(key) for key in STATEMENT_COLUMNS})
    return path


def _iso(utc_us: int) -> str:
    """The statement's own time format: no microseconds, `+00:00`, a space instead of `T`."""
    moment = dt.datetime.fromtimestamp(utc_us / 1_000_000, tz=dt.timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M:%S+00:00")


def statement_row(**over: object) -> dict:
    base = {
        "Account": "SIM-1",
        "Symbol": "MNQ",
        "B/S": "Buy",
        "Qty": 1,
        "Fill Price": 21_000.0,
        "Commission": 1.25,
        "ExecID": "e1",
        "Time": _iso(T0),
    }
    base.update(over)
    return base


# ── reading ─────────────────────────────────────────────────────────────────

def test_a_broker_statement_is_read_by_alias_not_by_our_column_names(tmp_path):
    path = statement(tmp_path, [statement_row()])
    rows = rec.read_statement(path, tz="UTC")
    assert len(rows) == 1
    assert rows[0].values["account_id"] == "SIM-1"
    assert rows[0].values["side"] == "buy"
    assert rows[0].values["quantity"] == 1.0
    assert rows[0].values["price"] == 21_000.0
    assert rows[0].values["commission"] == 1.25


def test_a_zone_less_statement_time_is_read_in_the_given_zone_never_as_utc(tmp_path):
    zone = ZoneInfo("America/New_York")
    local = dt.datetime.fromtimestamp(T0 / 1_000_000, tz=zone).strftime("%Y-%m-%d %H:%M:%S")
    path = statement(tmp_path, [statement_row(Time=local)])
    rows = rec.read_statement(path, tz="America/New_York")
    # The statement time is read in the given zone; asserting the instant, not a guessed UTC.
    expected = dt.datetime.fromtimestamp(T0 / 1_000_000, tz=dt.timezone.utc)
    assert rows[0].values["utc_us"] == int(expected.timestamp() * 1_000_000)


def test_a_statement_without_the_columns_that_identify_a_fill_is_refused(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("Symbol,Qty\nMNQ,1\n", encoding="utf-8")
    with pytest.raises(UsageError) as error:
        rec.read_statement(path)
    assert "account_id" in str(error.value)


# ── comparing ───────────────────────────────────────────────────────────────

def test_identical_sides_are_a_pass(tmp_path):
    directory = dataset(tmp_path, [fill()])
    report = rec.reconcile(directory, statement(tmp_path, [statement_row()]), tz="UTC")
    assert report["summary"]["status"] == "PASS"
    assert report["summary"]["matched"] == 1
    assert report["differences"] == []
    assert report["dataset"]["manifest_verified"] is True


def test_a_fill_the_statement_lists_and_the_dataset_lacks_fails(tmp_path):
    directory = dataset(tmp_path, [fill()])
    path = statement(tmp_path, [statement_row(), statement_row(ExecID="e2", Time=_iso(T0 + MINUTE))])
    report = rec.reconcile(directory, path, tz="UTC")
    assert report["summary"]["status"] == "FAIL"
    assert report["summary"]["missing_in_dataset"] == 1
    assert [f["code"] for f in report["findings"]] == ["RECONCILE_MISSING_FILL"]


def test_a_fill_the_dataset_has_and_the_statement_lacks_is_unknown_not_a_pass(tmp_path):
    """A statement covers a window; calling its edge a defect would be a guess."""
    directory = dataset(tmp_path, [fill(), fill(execution_id="e2", utc_us=T0 + MINUTE)])
    report = rec.reconcile(directory, statement(tmp_path, [statement_row()]), tz="UTC")
    assert report["summary"]["status"] == "UNKNOWN"
    assert report["summary"]["missing_in_statement"] == 1
    assert report["findings"][0]["code"] == "RECONCILE_UNMATCHED_FILL"
    assert report["findings"][0]["severity"] == "info"


def test_a_declared_complete_statement_turns_the_same_fill_into_a_failure(tmp_path):
    directory = dataset(tmp_path, [fill(), fill(execution_id="e2", utc_us=T0 + MINUTE)])
    report = rec.reconcile(
        directory, statement(tmp_path, [statement_row()]), tz="UTC", complete_statement=True
    )
    assert report["summary"]["status"] == "FAIL"
    assert report["findings"][0]["severity"] == "error"


def test_a_price_difference_records_both_values_and_fails(tmp_path):
    directory = dataset(tmp_path, [fill(price=21_000.0)])
    report = rec.reconcile(directory, statement(tmp_path, [statement_row(**{"Fill Price": 21_002.5})]), tz="UTC")
    assert report["summary"]["status"] == "FAIL"
    difference = report["differences"][0]
    assert difference["field"] == "price"
    assert difference["dataset"] == 21_000.0
    assert difference["statement"] == 21_002.5


def test_a_quantity_difference_is_a_different_field_from_a_price_difference(tmp_path):
    directory = dataset(tmp_path, [fill(quantity=2)])
    report = rec.reconcile(directory, statement(tmp_path, [statement_row(Qty=1)]), tz="UTC")
    assert [d["field"] for d in report["differences"]] == ["quantity"]


def test_a_commission_only_one_side_reports_leaves_the_net_figure_unsettled(tmp_path):
    directory = dataset(tmp_path, [fill(commission=None)])
    report = rec.reconcile(directory, statement(tmp_path, [statement_row()]), tz="UTC")
    assert report["summary"]["status"] == "UNKNOWN"
    assert report["findings"][0]["code"] == "RECONCILE_UNSETTLED"
    assert report["findings"][0]["severity"] == "warn"


def test_a_commission_difference_inside_the_tolerance_is_not_reported(tmp_path):
    directory = dataset(tmp_path, [fill(commission=1.25)])
    report = rec.reconcile(
        directory, statement(tmp_path, [statement_row(Commission=1.252)]), tz="UTC"
    )
    assert report["summary"]["status"] == "PASS"
    assert report["differences"] == []


def test_a_duplicate_statement_row_fails_even_when_the_values_agree(tmp_path):
    directory = dataset(tmp_path, [fill()])
    path = statement(tmp_path, [statement_row(), statement_row()])
    report = rec.reconcile(directory, path, tz="UTC")
    assert report["summary"]["status"] == "FAIL"
    assert report["findings"][0]["code"] == "RECONCILE_DUPLICATE_STATEMENT_ROW"


def test_a_fill_time_difference_beyond_one_second_is_unsettled(tmp_path):
    directory = dataset(tmp_path, [fill(utc_us=T0)])
    path = statement(tmp_path, [statement_row(Time=_iso(T0 + 5_000_000))])
    report = rec.reconcile(directory, path, tz="UTC")
    assert report["summary"]["status"] == "UNKNOWN"
    assert report["differences"][0]["field"] == "utc_us"


def test_a_tampered_dataset_is_refused_before_any_comparison(tmp_path):
    directory = dataset(tmp_path, [fill()])
    partition = next((directory / "executions").rglob("*.parquet"))
    partition.write_bytes(partition.read_bytes() + b"\0")
    with pytest.raises(UsageError) as error:
        rec.reconcile(directory, statement(tmp_path, [statement_row()]), tz="UTC")
    assert "manifest does not verify" in str(error.value)


def test_a_key_the_statement_cannot_provide_is_refused_not_guessed(tmp_path):
    """Some statements carry no execution id. That is a reason to name a key, not to invent one."""
    directory = dataset(tmp_path, [fill()])
    path = statement(tmp_path, [statement_row(ExecID="")])
    with pytest.raises(UsageError) as error:
        rec.reconcile(directory, path, tz="UTC")
    assert "execution_id" in str(error.value)


# ── command line ────────────────────────────────────────────────────────────

def test_the_exit_code_is_the_verdict(tmp_path):
    directory = dataset(tmp_path, [fill()])
    good = statement(tmp_path, [statement_row()], name="good.csv")
    bad = statement(tmp_path, [statement_row(), statement_row(ExecID="e9")], name="bad.csv")
    report_path = tmp_path / "report.json"

    assert cli.main(["reconcile", "--dataset", str(directory), "--statement", str(good), "--tz", "UTC"]) == 0
    assert (
        cli.main(
            ["reconcile", "--dataset", str(directory), "--statement", str(bad), "--tz", "UTC",
             "--report", str(report_path)]
        )
        == 2
    )
    body = json.loads(report_path.read_text(encoding="utf-8"))
    assert body["summary"]["status"] == "FAIL"
    assert body["statement"]["sha256"]
