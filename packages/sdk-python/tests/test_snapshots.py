"""Position and account snapshots: what a broker reported, and what must not be invented.

Each test here is a way to be wrong while looking right: a local timestamp read as UTC, a sign that
contradicts the reported direction, a position that vanishes because a field was missing, a zero
that stands in for an unreported number, or an export whose bytes change between two runs of the
same source.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import pathlib
from typing import Any

import pytest

from qril_connect import cli
from qril_connect.io_parquet import read_bars_parquet
from qril_connect.manifest import verify_manifest
from qril_connect.model import UsageError, utc_us
from qril_connect.snapshots import (
    fold,
    normalise_accounts,
    normalise_positions,
    read_accounts_csv,
    read_positions_csv,
    write_accounts,
    write_positions,
)

T0 = dt.datetime(2026, 11, 20, 21, 0, 0, tzinfo=dt.timezone.utc)
T0_US = utc_us(T0)


def _csv(path: pathlib.Path, header: list[str], rows: list[list[Any]]) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


POSITION_HEADER = [
    "Account",
    "Instrument",
    "Contract",
    "As Of",
    "Quantity",
    "Average Price",
    "Unrealized PnL",
    "Market Position",
    "Source",
]


def _position_rows() -> list[list[Any]]:
    return [
        [
            "SIM-1",
            "MNQ",
            "MNQ 12-26",
            "2026-11-20T21:00:00Z",
            "2",
            "20123.25",
            "150.00",
            "long",
            "nt8",
        ],
        ["SIM-1", "MNQ", "MNQ 03-27", "2026-11-20T21:00:00Z", "-1", "20500.5", "", "short", "nt8"],
        ["SIM-2", "ES", "ES 12-26", "2026-11-20T21:00:00Z", "0", "", "0", "flat", "nt8"],
    ]


def test_header_folding_survives_the_way_brokers_spell_things():
    assert fold("Fill Price") == fold("fill_price") == fold("FILLPRICE") == "fillprice"
    assert fold("Unrealized PnL") == "unrealizedpnl"


def test_positions_export_writes_partitions_manifest_and_a_clean_report(tmp_path):
    source = _csv(tmp_path / "positions.csv", POSITION_HEADER, _position_rows())
    out = tmp_path / "dataset"

    report = write_positions(out, read_positions_csv(source), source_path=source, tz="UTC")

    assert report["summary"]["status"] == "PASS"
    assert report["summary"]["positions"] == 3
    assert report["summary"]["completeness"] == "unverified"
    assert report["scope"] == "internal_consistency"
    assert verify_manifest(out) == []
    files = sorted(p.name for p in (out / "positions").rglob("*.parquet"))
    assert files == ["20261120.parquet", "20261120.parquet"]  # one partition per account
    assert sorted(p.parent.name for p in (out / "positions").rglob("*.parquet")) == [
        "SIM-1",
        "SIM-2",
    ]
    rows = read_bars_parquet(out / "positions" / "SIM-1" / "20261120.parquet")
    assert [row["contract"] for row in rows] == [
        "MNQ 03-27",
        "MNQ 12-26",
    ]  # sorted by moment, then contract
    # A flat position keeps null where the source reported nothing; 0 would be a price of zero.
    flat = read_bars_parquet(out / "positions" / "SIM-2" / "20261120.parquet")[0]
    assert flat["average_price"] is None
    assert flat["quantity"] == 0


def test_the_same_source_twice_produces_the_same_bytes(tmp_path):
    source = _csv(tmp_path / "positions.csv", POSITION_HEADER, _position_rows())
    first = write_positions(
        tmp_path / "a", read_positions_csv(source), source_path=source, tz="UTC", job_id="job-1"
    )
    second = write_positions(
        tmp_path / "b", read_positions_csv(source), source_path=source, tz="UTC", job_id="job-1"
    )

    assert first["dataset_id"] == second["dataset_id"]
    a = sorted(p for p in (tmp_path / "a").rglob("*.parquet"))
    b = sorted(p for p in (tmp_path / "b").rglob("*.parquet"))
    assert [p.read_bytes() for p in a] == [p.read_bytes() for p in b]


def test_a_local_timestamp_without_a_zone_is_refused_not_guessed(tmp_path):
    source = _csv(
        tmp_path / "positions.csv",
        ["Account", "Instrument", "Contract", "As Of", "Quantity"],
        [["SIM-1", "MNQ", "MNQ 12-26", "2026-11-20 16:00:00", "1"]],
    )
    with pytest.raises(UsageError) as error:
        read_positions_csv(source)
    assert "--tz" in str(error.value)

    rows = read_positions_csv(source, tz="America/New_York")
    assert rows[0]["as_of_utc_us"] == T0_US  # 16:00 New York is 21:00 UTC in November


def test_a_sign_that_contradicts_the_reported_direction_fails_the_export(tmp_path):
    source = _csv(
        tmp_path / "positions.csv",
        POSITION_HEADER,
        [
            [
                "SIM-1",
                "MNQ",
                "MNQ 12-26",
                "2026-11-20T21:00:00Z",
                "-2",
                "20123.25",
                "",
                "long",
                "nt8",
            ]
        ],
    )
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )

    assert report["summary"]["status"] == "FAIL"
    assert [finding["code"] for finding in report["findings"]] == ["POSITION_SIGN_CONFLICT"]
    # The row is written as it came: repairing it would hide the defect.
    rows = read_bars_parquet(tmp_path / "ds" / "positions" / "SIM-1" / "20261120.parquet")
    assert rows[0]["quantity"] == -2
    assert rows[0]["market_position"] == "long"


def test_a_row_without_quantity_is_refused_and_counted(tmp_path):
    source = _csv(
        tmp_path / "positions.csv",
        POSITION_HEADER,
        [
            ["SIM-1", "MNQ", "MNQ 12-26", "2026-11-20T21:00:00Z", "", "", "", "long", "nt8"],
            ["SIM-1", "NQ", "NQ 12-26", "2026-11-20T21:00:00Z", "1", "", "", "long", "nt8"],
        ],
    )
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )

    assert report["summary"]["status"] == "FAIL"
    assert report["summary"]["invalid_rows"] == 1
    assert report["summary"]["positions"] == 1
    codes = [finding["code"] for finding in report["findings"]]
    assert codes == ["SNAPSHOT_ROW_REJECTED"]
    written = read_bars_parquet(tmp_path / "ds" / "positions" / "SIM-1" / "20261120.parquet")
    assert [row["contract"] for row in written] == ["NQ 12-26"]


def test_identical_snapshots_collapse_and_counted(tmp_path):
    row = ["SIM-1", "MNQ", "MNQ 12-26", "2026-11-20T21:00:00Z", "2", "20123.25", "", "long", "nt8"]
    source = _csv(tmp_path / "positions.csv", POSITION_HEADER, [row, list(row)])
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )

    assert report["summary"]["duplicates_collapsed"] == 1
    assert report["summary"]["positions"] == 1
    assert report["summary"]["status"] == "FAIL"
    assert report["findings"][0]["code"] == "POSITION_DUPLICATE_SNAPSHOT"


def test_an_instrument_is_derived_from_the_contract_when_the_column_is_absent(tmp_path):
    source = _csv(
        tmp_path / "positions.csv",
        ["Account", "Contract", "As Of", "Quantity"],
        [["SIM-1", "MNQ 12-26", "2026-11-20T21:00:00Z", "1"]],
    )
    rows = read_positions_csv(source)
    unique, findings, _counts = normalise_positions(rows)
    assert unique[0]["instrument"] == "MNQ"
    assert findings == []


ACCOUNT_HEADER = [
    "Account",
    "As Of",
    "Provider",
    "Is Simulated",
    "Currency",
    "Cash",
    "Realized PnL",
    "Equity",
    "Buying Power",
]


def test_accounts_keep_absent_measures_absent_and_empty_ones_null(tmp_path):
    source = _csv(
        tmp_path / "accounts.csv",
        ACCOUNT_HEADER,
        [
            [
                "SIM-1",
                "2026-11-20T21:00:00Z",
                "NinjaTrader",
                "true",
                "usd",
                "50000",
                "125.5",
                "",
                "0",
            ]
        ],
    )
    out = tmp_path / "ds"
    report = write_accounts(out, read_accounts_csv(source), source_path=source, tz="UTC")

    assert report["summary"]["status"] == "PASS"
    assert verify_manifest(out) == []
    row = read_bars_parquet(out / "accounts" / "SIM-1" / "20261120.parquet")[0]
    assert row["currency"] == "USD"
    assert row["is_simulated"] is True
    assert row["cash"] == 50000.0
    assert row["equity"] is None  # column present, value empty
    assert row["buying_power"] == 0.0  # the provider reported zero, which is a number
    assert row["margin_used"] is None  # column absent entirely


def test_an_account_snapshot_without_any_measure_is_unknown_not_pass(tmp_path):
    source = _csv(
        tmp_path / "accounts.csv",
        ["Account", "As Of", "Provider"],
        [["SIM-1", "2026-11-20T21:00:00Z", "NinjaTrader"]],
    )
    report = write_accounts(
        tmp_path / "ds", read_accounts_csv(source), source_path=source, tz="UTC"
    )

    assert report["summary"]["status"] == "UNKNOWN"
    codes = [finding["code"] for finding in report["findings"]]
    assert codes == ["ACCOUNT_VALUES_EMPTY", "ACCOUNT_MODE_UNKNOWN"]
    assert report["findings"][1]["severity"] == "info"


def test_an_account_without_a_provider_is_refused(tmp_path):
    source = _csv(
        tmp_path / "accounts.csv",
        ["Account", "As Of", "Cash"],
        [["SIM-1", "2026-11-20T21:00:00Z", "1"]],
    )
    report = write_accounts(
        tmp_path / "ds", read_accounts_csv(source), source_path=source, tz="UTC"
    )
    assert report["summary"]["status"] == "FAIL"
    assert report["findings"][0]["code"] == "SNAPSHOT_ROW_REJECTED"
    assert "provider" in report["findings"][0]["detail"]


def test_two_account_rows_for_one_moment_are_one_defect(tmp_path):
    source = _csv(
        tmp_path / "accounts.csv",
        ACCOUNT_HEADER,
        [
            ["SIM-1", "2026-11-20T21:00:00Z", "NinjaTrader", "true", "USD", "1", "", "", ""],
            ["SIM-1", "2026-11-20T21:00:00Z", "NinjaTrader", "true", "USD", "2", "", "", ""],
        ],
    )
    unique, findings, counts = normalise_accounts(read_accounts_csv(source))
    assert counts["conflicts"] == 1
    assert len(unique) == 1
    assert [finding.code for finding in findings] == ["SNAPSHOT_DUPLICATE"]


def test_a_future_timestamp_is_a_defect(tmp_path):
    ahead = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    source = _csv(
        tmp_path / "positions.csv",
        POSITION_HEADER,
        [["SIM-1", "MNQ", "MNQ 12-26", ahead, "1", "", "", "long", "nt8"]],
    )
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )
    assert report["summary"]["status"] == "FAIL"
    assert [f["code"] for f in report["findings"]] == ["SNAPSHOT_IN_FUTURE"]


def test_the_cli_reports_exit_codes_a_script_can_branch_on(tmp_path, capsys):
    good = _csv(tmp_path / "positions.csv", POSITION_HEADER, _position_rows()[:1])
    assert (
        cli.main(["positions", "--csv", str(good), "--out", str(tmp_path / "ok"), "--tz", "UTC"])
        == 0
    )
    printed = capsys.readouterr().out
    assert "status    PASS" in printed
    assert "completeness unverified" in printed

    bad = _csv(
        tmp_path / "bad.csv",
        POSITION_HEADER,
        [["SIM-1", "MNQ", "MNQ 12-26", "2026-11-20T21:00:00Z", "-1", "", "", "long", "nt8"]],
    )
    assert (
        cli.main(["positions", "--csv", str(bad), "--out", str(tmp_path / "fail"), "--tz", "UTC"])
        == 2
    )

    accounts = _csv(
        tmp_path / "accounts.csv",
        ACCOUNT_HEADER,
        [["SIM-1", "2026-11-20T21:00:00Z", "NinjaTrader", "true", "USD", "1", "", "", ""]],
    )
    assert (
        cli.main(
            ["accounts", "--csv", str(accounts), "--out", str(tmp_path / "acc"), "--tz", "UTC"]
        )
        == 0
    )


def test_the_report_names_every_rule_it_emits(tmp_path):
    """The registry is a contract: a code in a report must be documented."""
    from qril_connect.validators import rules

    source = _csv(
        tmp_path / "positions.csv",
        POSITION_HEADER,
        [
            [
                "SIM-1",
                "MNQ",
                "MNQ 12-26",
                "2026-11-20T21:00:00Z",
                "-2",
                "20123.25",
                "",
                "long",
                "nt8",
            ]
        ],
    )
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )
    for finding in report["findings"]:
        assert rules.describe(finding["code"]).code == finding["code"]
    assert report["ruleset_version"] == rules.RULESET_VERSION
    stored = json.loads((tmp_path / "ds" / "quality_report.json").read_text(encoding="utf-8"))
    assert stored["findings"] == report["findings"]


def test_a_row_with_more_fields_than_the_header_is_refused_not_shifted(tmp_path):
    """One separator too many would write every value one column to the left."""
    source = tmp_path / "positions.csv"
    source.write_text(
        "Account;Instrument;Contract;As Of;Quantity;Market Position\n"
        "SIM-1;MNQ;MNQ 12-26;2026-11-20T21:00:00Z;2;long;EXTRA\n",
        encoding="utf-8",
    )
    report = write_positions(
        tmp_path / "ds", read_positions_csv(source), source_path=source, tz="UTC"
    )

    assert report["summary"]["status"] == "FAIL"
    assert report["summary"]["positions"] == 0
    assert report["summary"]["invalid_rows"] == 1
    assert "more than the header" in report["findings"][0]["detail"]
