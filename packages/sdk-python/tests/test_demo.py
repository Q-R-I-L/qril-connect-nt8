"""The demo dataset must produce exactly the documented defects — no more, no less.

This is the test that makes the README claim falsifiable. It runs everywhere, without
NinjaTrader and without market data.
"""

from __future__ import annotations

import json

from qril_connect.demo import build_demo
from qril_connect.validators.quality import validate_dataset

DOCUMENTED = {"MISSING_DAY", "DUPLICATE_RECORD", "TIME_SHIFT_DST"}


def test_demo_with_calendar_reports_exactly_three_defects(tmp_path):
    paths = build_demo(tmp_path)
    report = validate_dataset(paths["with_calendar"])

    error_codes = {f["code"] for f in report["findings"] if f["severity"] == "error"}
    assert error_codes == DOCUMENTED, {
        "unexpected error findings": sorted(error_codes - DOCUMENTED),
        "missing": sorted(DOCUMENTED - error_codes),
        "all": report["findings"],
    }
    assert report["summary"]["status"] == "FAIL"
    assert report["calendar"]["provided"] is True
    assert report["summary"]["cells_fail"] >= 1


def test_demo_without_calendar_is_unknown_not_pass(tmp_path):
    paths = build_demo(tmp_path)
    report = validate_dataset(paths["no_calendar"])

    assert report["calendar"]["provided"] is False
    codes = {f["code"] for f in report["findings"]}
    assert "CALENDAR_MISSING" in codes
    assert "COVERAGE_UNKNOWN" in codes
    # presence is still listed, but never as judged completeness
    assert all(c["expected"] == "unknown" for c in report["cells"])
    assert report["summary"]["cells_unknown"] == 0
    assert any(f["code"] == "COVERAGE_UNKNOWN" and f["severity"] == "warn" for f in report["findings"])


def test_clean_demo_passes(tmp_path):
    paths = build_demo(tmp_path)
    report = validate_dataset(paths["clean"])
    assert report["summary"]["status"] == "PASS", report["findings"]
    assert [f for f in report["findings"] if f["severity"] == "error"] == []


def test_demo_writes_report_and_manifest(tmp_path):
    paths = build_demo(tmp_path)
    dataset = paths["with_calendar"]
    assert (dataset / "manifest.json").exists()
    assert (dataset / "calendar.json").exists()
    assert (dataset / "bars").is_dir()
    manifest = json.loads((dataset / "manifest.json").read_text())
    assert manifest["source"]["kind"] == "synthetic"
    assert manifest["counts"]["exported_rows"] > 0
    assert manifest["schema_version"] == "1.0.0"


def test_holiday_is_not_a_gap(tmp_path):
    """A market closure must never be reported as missing data."""
    paths = build_demo(tmp_path)
    report = validate_dataset(paths["with_calendar"])
    labor_day_cells = [c for c in report["cells"] if c["day"] == "2026-09-07"]
    assert labor_day_cells, "the demo calendar declares 2026-09-07 as closed"
    assert all(c["expected"] == "optional" for c in labor_day_cells)
    assert all(c["status"] != "FAIL" for c in labor_day_cells)
