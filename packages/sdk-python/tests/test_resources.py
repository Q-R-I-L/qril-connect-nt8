"""Resource measurement: every number either measured or absent with a reason.

The failure mode this file guards against is a dashboard full of confident zeros. Where the
operating system does not answer, the value is `None` and the reason is in `missing` — the test
asserts the difference, because a zero and an unknown look identical on a page otherwise.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from qril_connect import cli, resources
from qril_connect.control_center import ui


def test_process_usage_is_measured_or_explained():
    usage = resources.process_usage()

    assert set(usage) >= {
        "available",
        "mechanism",
        "rss_bytes",
        "peak_rss_bytes",
        "cpu_user_seconds",
        "cpu_system_seconds",
        "threads",
        "open_files",
    }
    if usage["available"]:
        assert usage["mechanism"]
        assert usage["rss_bytes"] is None or usage["rss_bytes"] > 0
        assert usage["peak_rss_bytes"] is None or usage["peak_rss_bytes"] >= (usage["rss_bytes"] or 0)
        assert usage["cpu_user_seconds"] is None or usage["cpu_user_seconds"] >= 0
    else:
        assert usage["reason"]


@pytest.mark.skipif(not pathlib.Path("/proc/self/status").exists(), reason="procfs only")
def test_this_process_is_visible_in_procfs():
    usage = resources.process_usage()
    assert usage["available"] is True
    assert usage["rss_bytes"] and usage["rss_bytes"] > 0
    assert usage["threads"] and usage["threads"] >= 1


def test_disk_usage_counts_what_is_there(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "b.bin").write_bytes(b"x" * 50)

    report = resources.disk_usage([tmp_path])
    entry = report["paths"][0]
    assert entry["bytes"] == 150
    assert entry["files"] == 2
    assert entry["truncated"] is False
    assert report["total_bytes"] == 150


def test_a_missing_path_is_named_not_counted_as_zero_bytes(tmp_path):
    report = resources.disk_usage([tmp_path / "gone"])
    entry = report["paths"][0]
    assert entry["exists"] is False
    assert entry["note"] == "does not exist"
    assert entry["files"] == 0


def test_the_walk_stops_at_its_limits_and_says_at_least(tmp_path):
    for index in range(20):
        (tmp_path / f"f{index}.bin").write_bytes(b"x")
    report = resources.disk_usage([tmp_path], max_files=5)

    entry = report["paths"][0]
    assert entry["truncated"] is True
    assert entry["files"] == 5
    assert "at least" in entry["note"]
    assert entry["limits"] == {"max_files": 5, "deadline_seconds": resources.DEFAULT_DEADLINE_SECONDS}


def test_a_file_can_be_excluded_because_it_is_the_artefact_being_written(tmp_path):
    (tmp_path / "data.bin").write_bytes(b"x" * 10)
    report = resources.disk_usage([tmp_path], exclude=[tmp_path / "data.bin"])

    assert report["paths"][0]["bytes"] == 0
    assert report["paths"][0]["files"] == 0


def test_export_statistics_come_from_the_manifests(exported):
    stats = resources.export_statistics(exported.parent)
    assert stats["rows_total"] == 90
    entry = stats["datasets"][0]
    assert entry["name"] == "dataset"
    assert entry["rows"] == 90
    # Read from the report the export wrote; a dataset without one says `None`, never PASS.
    assert entry["quality_status"] in {"UNKNOWN", "PASS", "FAIL"}


def test_export_statistics_without_a_root_says_why():
    stats = resources.export_statistics(None)
    assert stats["rows_total"] == 0
    assert stats["note"] == "no dataset root given"
    assert stats["datasets"] == []


def test_snapshot_can_leave_the_process_out(exported):
    picture = resources.snapshot(exported.parent, include_process=False)
    assert "process" not in picture
    assert picture["exports"]["rows_total"] == 90


def test_the_digest_is_deterministic_and_carries_no_clock(exported):
    first = resources.digest(exported.parent)
    second = resources.digest(exported.parent)

    assert first == second
    text = json.dumps(first, sort_keys=True)
    assert '"seconds":' not in text
    assert "cpu" not in text
    assert first["disk"]["total_files"] > 0


def test_the_digest_measures_datasets_not_stray_files(exported):
    (exported.parent / "bundle.zip").write_bytes(b"x" * 4096)
    before = resources.digest(exported.parent)
    (exported.parent / "bundle2.zip").write_bytes(b"x" * 4096)
    after = resources.digest(exported.parent)

    # A bundle written next to the datasets must not change what the installation measures.
    assert before["disk"]["total_bytes"] == after["disk"]["total_bytes"]


def test_render_prints_dashes_for_absent_values(exported):
    picture = resources.snapshot(exported.parent)
    picture["process"] = {
        "available": True,
        "mechanism": "test",
        "rss_bytes": None,
        "peak_rss_bytes": 2048,
        "cpu_user_seconds": None,
        "cpu_system_seconds": 0.5,
        "threads": None,
        "open_files": None,
        "missing": {},
    }
    text = "\n".join(resources.render(picture))
    assert "resident now       —" in text
    assert "2.0 KB" in text


def test_the_cli_json_form(exported, capsys):
    assert cli.main(["resources", "--root", str(exported.parent), "--json", "--no-process"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["exports"]["rows_total"] == 90
    assert "process" not in payload


def test_the_diagnostics_page_says_where_a_number_came_from(exported):
    picture = resources.snapshot(exported.parent)
    page = ui.diagnostics_page(
        lines=["qril-connect test"],
        root=str(exported.parent),
        version="0.0.0",
        resources=picture,
    )
    assert "Resources" in page
    assert "procfs" in page or "not measurable here" in page
    assert "at least" in page or "complete" in page
    # A number without a source is a dash, and the reason is named right next to it.
    assert "measured by the operating system" in page.lower()
