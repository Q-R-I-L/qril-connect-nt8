"""The HTML report must be safe, offline and complete — three claims, three sets of tests.

The report is built from third-party data: contract names, provider labels and finding details come
from outside this tool. An unescaped report is stored XSS with a friendly filename. And "your data
stays local" is untrue the moment a report references a CDN.
"""

from __future__ import annotations

import json
import pathlib
import re

from qril_connect.demo import build_demo
from qril_connect.validators.quality import validate_dataset
from qril_connect.validators.report import render_html
from qril_connect.validators.rules import RULES, codes

CLEAN = "clean"
DEFECTIVE = "with_calendar"


def _report(tmp_path: pathlib.Path, name: str = DEFECTIVE) -> dict:
    paths = build_demo(tmp_path)
    calendar = json.loads((paths[name] / "calendar.json").read_text(encoding="utf-8"))
    from qril_connect.model import Calendar

    return validate_dataset(paths[name], calendar=Calendar.from_dict(calendar))


def test_report_states_the_verdict_and_the_ruleset(tmp_path):
    report = _report(tmp_path)
    page = render_html(report)
    assert report["summary"]["status"] == "FAIL"
    assert "FAIL" in page
    assert report["ruleset_version"] in page
    assert str(report["dataset_id"]) in page


def test_every_fired_code_appears_with_its_meaning(tmp_path):
    """A reader must not have to read source to learn what TIME_SHIFT_DST means."""
    report = _report(tmp_path)
    page = render_html(report)
    fired = {finding["code"] for finding in report["findings"]}
    assert fired, "the demo dataset is supposed to have defects"
    for code in fired:
        assert code in page
        assert RULES[code].title.split()[0] in page or RULES[code].title in page


def test_hostile_strings_are_escaped_not_executed(tmp_path):
    """Contract names and details come from the source data, so they are input, not markup."""
    report = _report(tmp_path)
    report["findings"][0]["detail"] = '<script>alert("xss")</script>'
    report["findings"][0]["contract"] = "<img src=x onerror=alert(1)>"
    report["cells"][0]["reason"] = "</td></tr><script>alert(2)</script>"
    report["dataset_id"] = "<b>dataset</b>"
    page = render_html(report)
    assert "<script" not in page.lower()
    assert "<img" not in page.lower()
    # The payload survives as *text*, escaped — visible to a reader, inert to a browser.
    assert "&lt;script&gt;alert" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert "&lt;b&gt;dataset&lt;/b&gt;" in page
    assert "&lt;/td&gt;&lt;/tr&gt;&lt;script&gt;" in page


def test_the_report_references_nothing_outside_itself(tmp_path):
    page = render_html(_report(tmp_path))
    assert "http://" not in page and "https://" not in page
    assert "<link" not in page.lower()
    assert "src=" not in page.lower()
    assert "@import" not in page
    assert "<script" not in page.lower()


def test_the_report_is_deterministic(tmp_path):
    """Same report in, same bytes out — otherwise it is not evidence."""
    report = _report(tmp_path)
    assert render_html(report) == render_html(report)


def test_a_clean_dataset_renders_without_findings(tmp_path):
    page = render_html(_report(tmp_path, CLEAN))
    assert "PASS" in page
    assert "No rule fired" in page


def test_report_survives_a_minimal_report_object():
    """The renderer must not require fields a caller cannot supply (defensive, not optimistic)."""
    minimal = {
        "schema_version": "1.0.0",
        "dataset_id": "x",
        "generated_at": "2026-11-23T00:00:00Z",
        "ruleset_version": "1.0.0",
        "calendar": {"provided": False, "name": None, "timezone": None},
        "summary": {
            "status": "UNKNOWN",
            "cells_total": 0,
            "cells_pass": 0,
            "cells_fail": 0,
            "cells_unknown": 0,
            "findings_total": 0,
        },
        "cells": [],
        "findings": [],
    }
    page = render_html(minimal)
    assert "UNKNOWN" in page
    assert "<script" not in page.lower()


def test_every_registered_rule_has_a_meaning_a_reader_can_use():
    for code in codes():
        rule = RULES[code]
        assert rule.title and rule.description, code
        assert rule.severity in ("error", "warn", "info"), code
        assert len(rule.description) > 40, f"{code} has a description too short to explain anything"
        assert re.fullmatch(r"[A-Z][A-Z0-9_]+", code), code
