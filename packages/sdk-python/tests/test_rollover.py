"""The rollover report: the seam is where a continuous series is destroyed or trusted.

Each test is a way the report could lie: accept a manifest that disagrees with its own files, miss a
day covered by two contracts, hide a roll into thin volume, or pretend the price gap is not there.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest

from qril_connect import cli, rollover
from qril_connect.continuous import build_continuous
from qril_connect.exporters.export import ExportRequest, export_rows
from qril_connect.model import UsageError

TZ = "America/New_York"
DAY0 = dt.date(2026, 9, 14)


def _rows(far_volume: int = 250, near_volume: int = 100, ramped: bool = True) -> list[dict]:
    """The far contract starts thin and takes over on day 3 — the volume rule has something to see."""
    from conftest import session_rows

    rows: list[dict] = []
    for offset in range(4):
        day = DAY0 + dt.timedelta(days=offset)
        far = 50 if ramped and offset < 2 else far_volume
        rows.extend(session_rows(day, "MNQ 12-26", base=21_000.0, volume=near_volume))
        rows.extend(session_rows(day, "MNQ 03-27", base=21_100.0, volume=far))
    return rows


def _dataset(tmp_path: pathlib.Path, rows: list[dict]) -> pathlib.Path:
    from conftest import write_source

    source = tmp_path / "source.csv"
    write_source(source, rows)
    dataset = tmp_path / "dataset"
    export_rows(rows, ExportRequest(source=source, out=dataset, tz=TZ))
    return dataset


@pytest.fixture
def volume_series(tmp_path):
    dataset = _dataset(tmp_path, _rows())
    out = tmp_path / "cont"
    build_continuous(dataset, out, rule="volume", tz=TZ)
    return out


def test_a_volume_roll_is_reported_with_its_seam(volume_series):
    result = rollover.report(volume_series, tz=TZ)
    assert result["summary"]["status"] == "PASS"
    assert result["summary"]["rolls"] == 1
    roll = result["rolls"][0]
    assert (roll["from"], roll["to"]) == ("MNQ 12-26", "MNQ 03-27")
    assert roll["day"] == "2026-09-16"
    assert roll["volume_to"] > roll["volume_from"]
    assert roll["gap_points"] is not None and abs(roll["gap_points"]) > 50
    assert result["series"]["back_adjusted"] is False


def test_a_manifest_that_names_a_roll_the_files_do_not_show_fails(volume_series):
    manifest_path = volume_series / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["derived"]["rolls"].append(
        {"day": "2026-09-20", "from": "MNQ 03-27", "to": "MNQ 06-27", "reason": "invented"}
    )
    manifest_path.write_text(json.dumps(manifest))
    result = rollover.report(volume_series, tz=TZ)
    assert result["summary"]["status"] == "FAIL"
    assert "ROLL_MANIFEST_INCONSISTENT" in {finding["code"] for finding in result["findings"]}


def test_a_day_covered_by_two_contracts_fails(volume_series):
    """Two contracts on one day means a day is counted twice — the report must say so."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    bars = volume_series / "bars" / "MNQ"
    old_day = bars / "MNQ_12-26" / "20260915.parquet"
    new_day = bars / "MNQ_03-27" / "20260915.parquet"
    table = pq.read_table(old_day)
    # The bar's own `contract` column decides which contract it belongs to, not its directory.
    index = table.schema.get_field_index("contract")
    table = table.set_column(index, "contract", pa.array(["MNQ 03-27"] * table.num_rows))
    pq.write_table(table, new_day)
    result = rollover.report(volume_series, tz=TZ)
    assert result["summary"]["status"] == "FAIL"
    codes = {finding["code"] for finding in result["findings"]}
    assert "ROLL_DOUBLE_COVERED_DAY" in codes


def test_a_calendar_roll_into_less_volume_is_named_not_hidden(tmp_path):
    dataset = _dataset(tmp_path, _rows(far_volume=5, near_volume=100, ramped=False))
    contracts = tmp_path / "contracts.json"
    contracts.write_text(
        json.dumps(
            [
                {"contract": "MNQ 12-26", "expiry": "2026-09-17"},
                {"contract": "MNQ 03-27", "expiry": "2027-03-19"},
            ]
        )
    )
    out = tmp_path / "cont"
    build_continuous(dataset, out, rule="calendar", roll_days=1, contracts_file=contracts, tz=TZ)
    result = rollover.report(out, tz=TZ)
    assert result["summary"]["status"] == "UNKNOWN"
    assert "ROLL_INTO_THIN_VOLUME" in {finding["code"] for finding in result["findings"]}
    assert result["rolls"][0]["volume_to"] < result["rolls"][0]["volume_from"]


def test_a_large_gap_is_only_reported_when_a_threshold_is_given(volume_series):
    quiet = rollover.report(volume_series, tz=TZ)
    assert "ROLL_GAP_LARGE" not in {finding["code"] for finding in quiet["findings"]}
    loud = rollover.report(volume_series, tz=TZ, max_gap_points=50.0)
    assert "ROLL_GAP_LARGE" in {finding["code"] for finding in loud["findings"]}
    assert loud["summary"]["status"] == "UNKNOWN"


def test_a_dataset_that_is_not_continuous_is_refused(tmp_path, volume_series):
    with pytest.raises(UsageError) as error:
        rollover.report(tmp_path / "dataset", tz=TZ)
    assert "not a continuous series" in str(error.value)


def test_the_manifest_naming_a_second_contract_without_a_roll_fails(volume_series):
    manifest_path = volume_series / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["derived"]["rolls"] = []
    manifest_path.write_text(json.dumps(manifest))
    result = rollover.report(volume_series, tz=TZ)
    assert result["summary"]["status"] == "FAIL"
    assert "ROLL_MANIFEST_INCONSISTENT" in {finding["code"] for finding in result["findings"]}


def test_the_command_exit_code_is_the_verdict_and_the_report_is_written(volume_series, tmp_path):
    report_path = tmp_path / "rolls.json"
    assert cli.main(["rollover", "--dataset", str(volume_series), "--tz", TZ, "--report", str(report_path)]) == 0
    body = json.loads(report_path.read_text())
    assert body["summary"]["rolls"] == 1

    manifest_path = volume_series / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["derived"]["rolls"].append({"day": "2026-09-30", "to": "MNQ 06-27"})
    manifest_path.write_text(json.dumps(manifest))
    assert cli.main(["rollover", "--dataset", str(volume_series), "--tz", TZ]) == 2
