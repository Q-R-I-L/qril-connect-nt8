"""The event log: redacted on write, bounded on disk, readable when it is damaged.

The log is the only artefact that is both useful and dangerous on the same line: it explains a
failure, and the reason a failure happens is often the token or the path. These tests therefore
read the *file*, not the viewer — a redaction that only exists in the page is not a redaction.
"""

from __future__ import annotations

import json
import pathlib

from qril_connect import cli
from qril_connect.control_center import ui
from qril_connect.diagnostics import TOKEN_PLACEHOLDER
from qril_connect.logs import (
    REDACTED_FIELD,
    EventLog,
    log_files,
    read_events,
    render,
    summarize,
)

SECRET = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c"


def make_log(tmp_path: pathlib.Path, level: str = "debug", **kwargs) -> EventLog:
    return EventLog(tmp_path / "state", level=level, secrets=kwargs.pop("secrets", []), **kwargs)


def test_an_event_round_trips_with_its_fields(tmp_path):
    log = make_log(tmp_path)
    log.info("export.finished", "bar export written", dataset="mnq-1m", rows=1234)

    report = read_events(tmp_path / "state")
    assert report["count"] == 1
    record = report["events"][0]
    assert record["event"] == "export.finished"
    assert record["fields"] == {"dataset": "mnq-1m", "rows": 1234}
    assert record["ts"].endswith("+00:00")
    assert report["malformed_lines"] == 0


def test_the_token_never_reaches_the_file(tmp_path):
    log = make_log(tmp_path, secrets=[SECRET])
    log.error("addon.failed", f"pipe refused for token {SECRET}")

    raw = (tmp_path / "state" / "logs" / "agent.log").read_text(encoding="utf-8")
    assert SECRET not in raw
    assert TOKEN_PLACEHOLDER in raw
    assert read_events(tmp_path / "state")["events"][0]["message"].endswith(TOKEN_PLACEHOLDER)


def test_a_field_that_sounds_like_a_secret_is_dropped_without_looking(tmp_path):
    log = make_log(tmp_path, secrets=[SECRET])
    log.info("pairing", "adopted", api_token="whatever-this-is", account_id="SIM-1")

    record = read_events(tmp_path / "state")["events"][0]
    assert record["fields"]["api_token"] == REDACTED_FIELD
    assert "whatever-this-is" not in (tmp_path / "state" / "logs" / "agent.log").read_text()
    assert record["fields"]["account_id"] == "SIM-1"


def test_the_home_directory_and_the_configured_root_are_cut(tmp_path):
    home = str(pathlib.Path.home())
    log = EventLog(tmp_path / "state", level="debug", roots=[tmp_path / "data"])
    log.warning("export.failed", f"could not write below {home} and {tmp_path / 'data'}")

    message = read_events(tmp_path / "state")["events"][0]["message"]
    assert home not in message
    assert str(tmp_path / "data") not in message


def test_the_level_is_a_floor_not_an_equality(tmp_path):
    log = make_log(tmp_path, level="debug")
    log.debug("a", "one")
    log.info("b", "two")
    log.error("c", "three")

    assert [r["event"] for r in read_events(tmp_path / "state", level="warning")["events"]] == ["c"]
    assert read_events(tmp_path / "state", level="warning")["filters"]["level"] == "warning"
    assert len(read_events(tmp_path / "state", level="debug")["events"]) == 3


def test_a_level_below_the_threshold_writes_nothing(tmp_path):
    log = make_log(tmp_path, level="warning")
    assert log.debug("a", "not written") is None
    assert log_files(tmp_path / "state") == []


def test_the_event_filter_is_exact(tmp_path):
    log = make_log(tmp_path)
    log.info("export.finished", "one")
    log.info("export.started", "two")

    report = read_events(tmp_path / "state", event="export.finished")
    assert report["count"] == 1
    assert report["events"][0]["message"] == "one"


def test_rotation_keeps_the_declared_number_of_files(tmp_path):
    # 1 KB of room, three files: the fourth write pushes the first one out, not into a bug.
    log = make_log(tmp_path, max_bytes=1024, keep=3)
    for index in range(40):
        log.info("stress", f"line {index} " + "x" * 60)

    files = log_files(tmp_path / "state")
    assert len(files) <= 3
    assert files[0].name == "agent.log"
    assert files[1].name == "agent.1.log"
    # The newest lines are in the newest file, and reading the directory does not crash on the
    # half-line that a rotation can leave at the top of an older file.
    report = read_events(tmp_path / "state", limit=5)
    assert report["count"] == 5
    # The newest line is the last write, wherever rotation put it.
    assert "line 39" in report["events"][-1]["message"]


def test_keep_one_truncates_instead_of_rotating(tmp_path):
    log = make_log(tmp_path, max_bytes=1024, keep=1)
    for index in range(30):
        log.info("stress", f"line {index} " + "y" * 60)
    assert [path.name for path in log_files(tmp_path / "state")] == ["agent.log"]


def test_a_damaged_line_is_counted_not_fatal(tmp_path):
    log = make_log(tmp_path)
    log.info("good", "written")
    path = tmp_path / "state" / "logs" / "agent.log"
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"ts": "2026-11-24T09:00:00.000+00:00", "level": "info"\n')

    report = read_events(tmp_path / "state")
    assert report["malformed_lines"] == 1
    assert report["events"][0]["event"] == "good"


def test_no_directory_is_an_empty_report_not_an_error(tmp_path):
    report = read_events(tmp_path / "nothing-here")
    assert report["files"] == []
    assert report["events"] == []
    assert "nothing-here" in report["directory"]


def test_an_unwritable_directory_never_raises(tmp_path):
    blocker = tmp_path / "state"
    blocker.write_text("not a directory", encoding="utf-8")
    log = EventLog(blocker, level="debug")
    assert log.info("a", "b") is None


def test_summarize_counts_and_is_deterministic(tmp_path):
    log = make_log(tmp_path)
    log.info("export.finished", "one")
    log.info("export.finished", "two")
    log.error("cli.error", "three")

    events = read_events(tmp_path / "state")["events"]
    summary = summarize(events)
    assert summary["entries"] == 3
    assert summary["by_level"]["info"] == 2
    assert summary["by_event"]["export.finished"] == 2
    assert summary["first_ts"] and summary["last_ts"]
    assert summarize(events) == summarize(events)


def test_render_is_plain_text_with_the_fields_indented(tmp_path):
    log = make_log(tmp_path)
    log.info("export.finished", "written", rows=3)
    lines = render(read_events(tmp_path / "state"))

    assert any("export.finished" in line for line in lines)
    assert any(line.strip().startswith("rows=3") for line in lines)


def test_the_cli_tail_and_the_usage_error(tmp_path, capsys):
    log = make_log(tmp_path)
    for index in range(5):
        log.info("stress", f"line {index}")

    assert cli.main(["logs", "--state", str(tmp_path / "state"), "--tail", "2"]) == 0
    output = capsys.readouterr().out
    assert "line 4" in output and "line 0" not in output

    assert cli.main(["logs", "--level", "loud"]) == 1
    assert "not a log level" in capsys.readouterr().err

    assert cli.main(["logs", "--state", str(tmp_path / "state"), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 5


def test_the_page_escapes_what_a_log_line_can_carry(tmp_path):
    log = make_log(tmp_path)
    log.error("cli.error", '<img src=x onerror="alert(1)">')
    report = read_events(tmp_path / "state")
    page = ui.logs_page(report)

    assert "<img src=x" not in page
    assert "&lt;img src=x" in page
    assert 'href="/ui/logs?level=error"' in page


def test_the_page_says_when_there_is_nothing(tmp_path):
    page = ui.logs_page(read_events(tmp_path / "empty"))
    assert "no event in this state directory yet" in page
