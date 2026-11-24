"""The rule registry and the code must not drift apart in either direction.

A registry that lists rules nobody emits is documentation of an intention. A code that is emitted
without being registered is an undocumented output — the thing a user filters on and a bug report
quotes. These tests close both gaps by reading the source.
"""

from __future__ import annotations

import pathlib
import re

from qril_connect.validators import rules

SRC = pathlib.Path(__file__).resolve().parents[1] / "src/qril_connect"
#: Where a finding can be emitted, relative to the package root. The list is explicit on
#: purpose: a new module that emits a code has to be added here, and that is the moment someone
#: reads this test.
EMITTING_MODULES = (
    "validators/quality.py",
    "exporters/tick.py",
    "executions.py",
    "reconcile.py",
    "rollover.py",
    "snapshots.py",
)

# `_finding("CODE"` or `_finding(\n    "CODE"`
CALL = re.compile(r"_finding\(\s*\"([A-Z][A-Z0-9_]+)\"")
# Codes can also be chosen into a variable before the call (`code = "ZERO_PRICE" if …`), so a
# literal anywhere in an emitting module counts as used.
LITERAL = re.compile(r"\"([A-Z][A-Z0-9_]+)\"")


def _emitted() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for module in EMITTING_MODULES:
        text = (SRC / module).read_text(encoding="utf-8")
        out[module] = set(CALL.findall(text)) | (set(LITERAL.findall(text)) & set(rules.RULES))
    return out


def test_every_emitted_code_is_registered():
    """An unregistered code is an undocumented contract."""
    missing: dict[str, list[str]] = {}
    for module, codes in _emitted().items():
        unknown = sorted(code for code in codes if code not in rules.RULES)
        if unknown:
            missing[module] = unknown
    assert missing == {}, f"emitted but not registered: {missing}"


def test_every_registered_rule_is_actually_used():
    """A rule nobody can emit is a promise the tool does not keep."""
    used = set().union(*_emitted().values())
    unused = sorted(set(rules.RULES) - used)
    assert unused == [], f"registered but never emitted: {unused}"


def test_the_registry_covers_the_codes_the_tests_expect():
    """The demo's three defects and the two coverage codes are contractual, not incidental."""
    for code in ("MISSING_DAY", "DUPLICATE_TICK", "DUPLICATE_RECORD", "TIME_SHIFT_DST",
                 "CALENDAR_MISSING", "COVERAGE_UNKNOWN"):
        assert code in rules.RULES, code


def test_codes_are_unique_and_well_formed():
    seen = set()
    for code, rule in rules.RULES.items():
        assert rule.code == code, f"{code}: rule.code disagrees with its key"
        assert re.fullmatch(r"[A-Z][A-Z0-9_]{4,}", code), code
        assert code not in seen
        seen.add(code)


def test_unknown_codes_raise():
    try:
        rules.describe("NOT_A_RULE")
    except KeyError as error:
        assert "NOT_A_RULE" in str(error)
    else:  # pragma: no cover - the assertion above is the point
        raise AssertionError("describe() must refuse an unregistered code")


def test_the_ruleset_version_is_declared_once():
    """Every schema, report and registry statement must agree on one ruleset version."""
    from qril_connect.model import RULESET_VERSION

    assert re.fullmatch(r"\d+\.\d+\.\d+", RULESET_VERSION)
    assert rules.RULESET_VERSION == RULESET_VERSION
    for rule in rules.RULES.values():
        assert rule.since == "1.0.0" or rule.since <= rules.RULESET_VERSION
