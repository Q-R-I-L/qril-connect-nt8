"""The CLI contract: exit codes, report files, and the refusal paths.

Exit codes are documented as an interface, so they are tested as one — in-process, so the
test asserts the code a script would branch on.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import pathlib

from qril_connect import cli


def run(*argv: str) -> int:
    return cli.main(list(argv))


def _reference_csv(dataset: pathlib.Path, target: pathlib.Path, tz: str) -> pathlib.Path:
    """Write a NinjaTrader-style export (semicolon, local wall-clock times)."""
    from zoneinfo import ZoneInfo

    from qril_connect.io_parquet import read_bars_parquet_dir

    rows = sorted(read_bars_parquet_dir(dataset / "bars"), key=lambda r: r["bar_utc_us"])
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["Date/Time", "Open", "High", "Low", "Close", "Volume"])
        for row in rows:
            local = dt.datetime.fromtimestamp(
                row["bar_utc_us"] / 1_000_000, tz=dt.timezone.utc
            ).astimezone(ZoneInfo(tz))
            writer.writerow(
                [
                    local.strftime("%Y-%m-%d %H:%M:%S"),
                    row["open"],
                    row["high"],
                    row["low"],
                    row["close"],
                    row["volume"],
                ]
            )
    return target


def test_version_and_doctor_exit_zero(capsys):
    assert run("version") == 0
    assert "schema" in capsys.readouterr().out
    assert run("doctor") == 0
    assert "pyarrow" in capsys.readouterr().out


def test_demo_then_validate_gives_the_documented_exit_codes(tmp_path, capsys):
    out = tmp_path / "demo"
    assert run("demo", "--out", str(out)) == 0
    assert run("validate", str(out / "clean")) == 0
    # defects AND a calendar: the data fails
    assert run("validate", str(out / "with_calendar")) == 2
    # same defects, no calendar: still a FAIL, but coverage is UNKNOWN and the report says so
    assert run("validate", str(out / "no_calendar")) == 2
    no_calendar = json.loads((out / "no_calendar" / "quality_report.json").read_text())
    assert no_calendar["calendar"]["provided"] is False
    assert {f["code"] for f in no_calendar["findings"]} >= {"COVERAGE_UNKNOWN"}
    captured = capsys.readouterr().out
    assert "MISSING_DAY" in captured


def test_validate_writes_json_and_html(tmp_path, capsys):
    out = tmp_path / "demo"
    run("demo", "--out", str(out))
    report_path = tmp_path / "report.json"
    html_path = tmp_path / "report.html"
    assert run("validate", str(out / "clean"), "--json", str(report_path), "--html", str(html_path)) == 0
    report = json.loads(report_path.read_text())
    assert report["summary"]["status"] == "PASS"
    assert "<html" in html_path.read_text()


def test_export_then_manifest_then_verify(tmp_path, capsys, source_csv, calendar_file):
    source, rows = source_csv
    out = tmp_path / "ds"
    assert (
        run(
            "export",
            "--csv",
            str(source),
            "--out",
            str(out),
            "--tz",
            "America/New_York",
            "--calendar",
            str(calendar_file),
        )
        == 0
    )
    assert (out / "manifest.json").is_file()
    assert (out / "quality_report.json").is_file()
    assert run("manifest", str(out)) == 0

    reference = _reference_csv(out, tmp_path / "nt8.csv", "America/New_York")
    assert run("verify", str(out), "--reference", str(reference)) == 0
    assert "status         PASS" in capsys.readouterr().out


def test_manifest_fails_after_tampering(tmp_path, source_csv):
    source, _rows = source_csv
    out = tmp_path / "ds"
    run("export", "--csv", str(source), "--out", str(out), "--tz", "America/New_York")
    target = sorted((out / "bars").rglob("*.parquet"))[0]
    target.write_bytes(target.read_bytes() + b"\x00")
    assert run("manifest", str(out)) == 2


def test_export_with_both_formats(tmp_path, source_csv, calendar_file):
    source, _rows = source_csv
    out = tmp_path / "ds"
    assert (
        run(
            "export",
            "--csv",
            str(source),
            "--out",
            str(out),
            "--tz",
            "America/New_York",
            "--calendar",
            str(calendar_file),
            "--format",
            "parquet,csv",
        )
        == 0
    )
    assert list((out / "bars").rglob("*.csv"))


def test_export_without_tz_for_local_timestamps_is_a_usage_error(tmp_path):
    source = tmp_path / "local.csv"
    source.write_text(
        "instrument,contract,time,open,high,low,close,volume\n"
        "MNQ,MNQ 12-26,2026-09-14 09:31:00,21000,21001,20999,21000.5,10\n"
    )
    assert run("export", "--csv", str(source), "--out", str(tmp_path / "ds")) == 1


def test_unknown_format_is_a_usage_error(tmp_path, source_csv):
    source, _rows = source_csv
    assert (
        run(
            "export",
            "--csv",
            str(source),
            "--out",
            str(tmp_path / "ds"),
            "--tz",
            "America/New_York",
            "--format",
            "feather",
        )
        == 1
    )


def test_validate_on_a_missing_dataset_is_a_usage_error(tmp_path):
    assert run("validate", str(tmp_path / "nope")) == 1


def test_continuous_from_the_cli(tmp_path, capsys, source_csv):
    source, _rows = source_csv
    out = tmp_path / "ds"
    run("export", "--csv", str(source), "--out", str(out), "--tz", "America/New_York")
    derived = tmp_path / "cont"
    assert run("continuous", str(out), "--out", str(derived), "--tz", "America/New_York") == 0
    assert "back-adjusted" in capsys.readouterr().out
    assert (derived / "manifest.json").is_file()


def test_resume_flag_is_accepted_and_idempotent(tmp_path, source_csv, calendar_file):
    source, _rows = source_csv
    out = tmp_path / "ds"
    args = (
        "export",
        "--csv",
        str(source),
        "--out",
        str(out),
        "--tz",
        "America/New_York",
        "--calendar",
        str(calendar_file),
    )
    assert run(*args) == 0
    assert run(*args, "--resume") == 0
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["export_status"] == "COMPLETE"


def test_jobs_through_the_cli(tmp_path, capsys, source_csv):
    """The queue is a CLI surface: submit, list, run, show — with exit codes a script can branch on."""
    source, _rows = source_csv
    state = tmp_path / "state"
    out = tmp_path / "ds"
    common = ("--state", str(state))

    assert run("jobs", "submit", "--csv", str(source), "--out", str(out), "--tz", "America/New_York", *common) == 0
    assert "queued    job-" in capsys.readouterr().out

    assert run("jobs", "list", *common) == 0
    listing = capsys.readouterr().out
    assert "QUEUED" in listing and str(out) in listing

    # No calendar in this dataset, so quality is UNKNOWN — the job exits 3, exactly like `export`.
    assert run("jobs", "run", *common) == 3
    assert "COMPLETE" in capsys.readouterr().out
    assert (out / "manifest.json").is_file()

    job_id = json.loads((state / "jobs").glob("*.json").__next__().read_text())["job_id"]
    assert run("jobs", "show", job_id, *common) == 0
    shown = capsys.readouterr().out
    assert "history" in shown and "attempt 1" in shown

    # A queue refuses a request it cannot honour, and says so through the exit code.
    assert run("jobs", "submit", "--csv", str(tmp_path / "nope.csv"), "--out", str(tmp_path / "x"), *common) == 1
    assert "does not exist" in capsys.readouterr().err


def test_jobs_cancel_and_recover_from_the_cli(tmp_path, capsys, source_csv):
    source, _rows = source_csv
    state = tmp_path / "state"
    common = ("--state", str(state))
    run("jobs", "submit", "--csv", str(source), "--out", str(tmp_path / "ds"), "--tz", "America/New_York", *common)
    capsys.readouterr()
    job_id = json.loads((state / "jobs").glob("*.json").__next__().read_text())["job_id"]

    assert run("jobs", "cancel", job_id, *common) == 0
    assert "CANCELLED" in capsys.readouterr().out
    assert run("jobs", "run", *common) == 0
    assert "nothing queued" in capsys.readouterr().out

    assert run("jobs", "recover", *common) == 0
    assert "no orphaned jobs" in capsys.readouterr().out
