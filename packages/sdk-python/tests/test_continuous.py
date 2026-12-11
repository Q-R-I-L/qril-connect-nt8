"""Continuous series: forward-only rolls, no back-adjustment, source untouched."""

from __future__ import annotations

import datetime as dt
import hashlib
import json

import pytest

from qril_connect.continuous import build_continuous, contract_delivery, roll_plan
from qril_connect.exporters.export import ExportRequest, export_rows
from qril_connect.model import UsageError

TZ = "America/New_York"


def _rows() -> list[dict]:
    from conftest import session_rows

    rows: list[dict] = []
    for offset in range(4):
        day = dt.date(2026, 9, 14) + dt.timedelta(days=offset)
        near = session_rows(day, "MNQ 12-26", base=21_000.0, volume=100)
        far = session_rows(day, "MNQ 03-27", base=21_100.0, volume=50)
        if offset >= 2:
            far = [dict(row, volume=row["volume"] + 200) for row in far]
        rows.extend(near)
        rows.extend(far)
    return rows


@pytest.fixture
def two_contracts(tmp_path):
    rows = _rows()
    source = tmp_path / "source.csv"
    from conftest import write_source

    write_source(source, rows)
    dataset = tmp_path / "dataset"
    export_rows(rows, ExportRequest(source=source, out=dataset, tz=TZ))
    return dataset, rows


def test_contract_codes_carry_the_delivery_month():
    assert contract_delivery("MNQ 12-26") == (2026, 12)
    assert contract_delivery("MNQZ26") == (2026, 12)
    assert contract_delivery("ES 03-27") == (2027, 3)
    assert contract_delivery("nonsense") is None


def test_volume_rule_rolls_forward_once(tmp_path, two_contracts):
    dataset, _ = two_contracts
    manifest = build_continuous(dataset, tmp_path / "cont", rule="volume", tz=TZ)

    rolls = manifest["derived"]["rolls"]
    assert len(rolls) == 1, rolls
    assert rolls[0]["from"] == "MNQ 12-26"
    assert rolls[0]["to"] == "MNQ 03-27"
    assert rolls[0]["day"] == "2026-09-16"
    assert "volume:" in rolls[0]["reason"]


def test_volume_never_rolls_back(tmp_path, two_contracts):
    dataset, _ = two_contracts
    manifest = build_continuous(dataset, tmp_path / "cont", rule="volume", tz=TZ)
    targets = [roll["to"] for roll in manifest["derived"]["rolls"]]
    assert targets == sorted(targets, key=lambda name: contract_delivery(name) or (0, 0))


def test_calendar_rule_needs_expiries(tmp_path, two_contracts):
    dataset, _ = two_contracts
    with pytest.raises(UsageError, match="expiry"):
        build_continuous(dataset, tmp_path / "cont", rule="calendar", roll_days=1, tz=TZ)


def test_calendar_rule_rolls_before_expiry(tmp_path, two_contracts):
    dataset, _ = two_contracts
    contracts = tmp_path / "contracts.json"
    contracts.write_text(
        json.dumps(
            [
                {"contract": "MNQ 12-26", "expiry": "2026-09-16"},
                {"contract": "MNQ 03-27", "expiry": "2027-03-19"},
            ]
        )
    )
    manifest = build_continuous(
        dataset, tmp_path / "cont", rule="calendar", roll_days=1, contracts_file=contracts, tz=TZ
    )
    rolls = manifest["derived"]["rolls"]
    assert [roll["day"] for roll in rolls] == ["2026-09-15"]


def test_not_back_adjusted_and_source_untouched(tmp_path, two_contracts):
    dataset, rows = two_contracts
    before = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((dataset / "bars").rglob("*.parquet"))
    }
    manifest = build_continuous(dataset, tmp_path / "cont", rule="volume", tz=TZ)
    after = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((dataset / "bars").rglob("*.parquet"))
    }
    assert before == after, "the derived series must not modify its source"
    assert manifest["derived"]["back_adjusted"] is False

    from qril_connect.io_parquet import read_bars_parquet_dir

    derived = read_bars_parquet_dir(tmp_path / "cont" / "bars")
    source_prices = {(row["contract"], row["bar_utc_us"]): row["close"] for row in rows}
    for row in derived:
        assert row["close"] == source_prices[(row["contract"], row["bar_utc_us"])]


def test_every_row_names_the_contract_that_traded(tmp_path, two_contracts):
    dataset, _ = two_contracts
    build_continuous(dataset, tmp_path / "cont", rule="volume", tz=TZ)
    from qril_connect.io_parquet import read_bars_parquet_dir

    derived = read_bars_parquet_dir(tmp_path / "cont" / "bars")
    contracts = {row["contract"] for row in derived}
    assert contracts == {"MNQ 12-26", "MNQ 03-27"}
    assert all(row["source"] == "derived:continuous" for row in derived)


def test_refuses_to_overwrite_its_source(tmp_path, two_contracts):
    dataset, _ = two_contracts
    with pytest.raises(UsageError):
        build_continuous(dataset, dataset, rule="volume", tz=TZ)


def test_the_roll_plan_names_the_decision_and_writes_nothing(tmp_path, two_contracts):
    dataset, _contracts = two_contracts
    before = {p.name for p in dataset.rglob("*")}
    plan = roll_plan(dataset, rule="volume", tz=TZ)

    assert plan["instrument"] == "MNQ"
    assert plan["rule"] == "volume"
    assert len(plan["rolls"]) == 1
    roll = plan["rolls"][0]
    assert roll["from"] == "MNQ 12-26" and roll["to"] == "MNQ 03-27"
    assert roll["day"] == "2026-09-16"  # the day the far contract's volume overtakes
    assert "volume:" in roll["reason"]
    # The plan is read-only: the dataset is unchanged, no series directory appeared.
    assert {p.name for p in dataset.rglob("*")} == before


def test_the_roll_plan_and_the_series_agree(tmp_path, two_contracts):
    dataset, _rows = two_contracts
    contracts = tmp_path / "contracts.json"
    contracts.write_text(
        json.dumps(
            [
                {"contract": "MNQ 12-26", "expiry": "2026-09-16"},
                {"contract": "MNQ 03-27", "expiry": "2027-03-19"},
            ]
        )
    )
    plan = roll_plan(dataset, rule="calendar", roll_days=1, contracts_file=contracts, tz=TZ)
    manifest = build_continuous(
        dataset, tmp_path / "series", rule="calendar", roll_days=1, contracts_file=contracts, tz=TZ
    )
    assert plan["rolls"] == manifest["derived"]["rolls"]


def test_the_roll_plan_needs_expiries_for_the_calendar_rule(tmp_path, two_contracts):
    dataset, _rows = two_contracts
    with pytest.raises(UsageError, match="expiry"):
        roll_plan(dataset, rule="calendar", roll_days=1, tz=TZ)
