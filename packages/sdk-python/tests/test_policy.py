"""The order policy file: fail-closed defaults, a canonical form, and an honest verdict.

The point of these tests is not that a JSON file can be written. It is that no typing mistake in
that file can arm the order path, that the Python writer and the C# evaluator read the same bytes
(the fixture in `packages/data-contracts/policies/` is parsed by the .NET self-test), and that the
command line says out loud which of the three states the guard is in.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from qril_connect import policy
from qril_connect.cli import main

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "packages/data-contracts/policies/order-policy.example.json"


def test_missing_file_is_the_fail_closed_defaults(tmp_path: pathlib.Path) -> None:
    values, problems, path = policy.read(tmp_path / "absent.json")

    assert problems == []
    assert values["enabled"] is False
    assert values["dry_run"] is True, "a policy that arms nothing must still not send"
    assert values["allowed_accounts"] == []
    assert not pathlib.Path(path).exists()


@pytest.mark.parametrize(
    "given",
    [
        {"enabled": "true"},
        {"enabled": 1},
        {"dry_run": "no"},
        {"sim_only": None},
        {"max_quantity": "5"},
        {"max_quantity": 0},
        {"max_quantity": -1},
        {"max_notional": -1},
        {"max_orders_per_minute": True},
        {"max_orders_per_minute": 1.5},
        {"allowed_accounts": "Sim101"},
        {"allowed_accounts": [""]},
        {"allowed_accounts": [7]},
        {"schema": 2},
        {"schema": "1"},
        {"max_notional_typo": 100},
    ],
)
def test_any_mistake_refuses_the_file(given: dict[str, object]) -> None:
    assert policy.check(policy.normalise(given)), f"{given} was accepted"
    with pytest.raises(policy.PolicyError):
        policy.canonical_bytes(given)


def test_enabled_without_accounts_is_a_configuration_error() -> None:
    problems = policy.check(policy.normalise({"enabled": True}))
    assert any("allowed_accounts" in problem for problem in problems)


def test_canonical_form_matches_the_fixture_the_csharp_side_reads() -> None:
    # One file, two readers. If this assertion fails, the .NET self-test is reading a
    # different document than the writer produces — and the guard on the trading host
    # would be judging a format nobody verified.
    assert FIXTURE.exists(), f"shared fixture missing: {FIXTURE}"
    written = policy.canonical_bytes(
        {
            "schema": policy.SCHEMA_VERSION,
            "enabled": False,
            "dry_run": True,
            "sim_only": True,
            "allowed_accounts": ["Sim101"],
            "max_quantity": 5,
            "max_notional": 5000,
            "max_orders_per_minute": 20,
        }
    )
    assert written == FIXTURE.read_bytes()


def test_write_is_private_and_reads_back_identically(tmp_path: pathlib.Path) -> None:
    target = tmp_path / "state" / "policy.json"
    values = {"enabled": True, "allowed_accounts": ["Sim101"], "max_quantity": 2}

    written = policy.write(target, values)
    assert written == target
    assert target.read_bytes() == policy.canonical_bytes(values)
    assert target.stat().st_mode & 0o777 == 0o600, "a file that names accounts is not world-readable"

    reread, problems, _ = policy.read(target)
    assert problems == []
    assert reread["enabled"] is True
    assert reread["dry_run"] is True, "enabling alone must not switch the dry run off"
    assert reread["allowed_accounts"] == ["Sim101"]
    assert reread["max_quantity"] == 2

    policy.write(target, values)
    assert target.read_bytes() == policy.canonical_bytes(values), "two writes, two different files"


def test_write_refuses_an_invalid_policy_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    target = tmp_path / "policy.json"
    with pytest.raises(policy.PolicyError):
        policy.write(target, {"enabled": True, "allowed_accounts": "Sim101"})
    assert not target.exists()


def test_arguments_change_only_what_was_named() -> None:
    base = {"enabled": True, "allowed_accounts": ["Sim101"], "max_quantity": 2}

    merged = policy.from_arguments(base, max_quantity=4)
    assert merged["max_quantity"] == 4
    assert merged["allowed_accounts"] == ["Sim101"]
    assert merged["enabled"] is True

    merged = policy.from_arguments(base, accounts=["b-2", "A-1", "a-1"])
    assert merged["allowed_accounts"] == ["A-1", "a-1", "b-2"], "sorted, de-duplicated, stable"

    merged = policy.from_arguments(base, sim_only=False)
    assert merged["sim_only"] is False
    assert policy.check(merged) == []


def test_integral_floats_become_integers() -> None:
    merged = policy.normalise({"max_quantity": 5.0, "max_notional": 2500.0})
    assert merged["max_quantity"] == 5
    assert merged["max_notional"] == 2500
    assert b"5.0" not in policy.canonical_bytes(merged)


def test_verdict_names_the_state() -> None:
    disabled = policy.normalise({})
    dry = policy.normalise({"enabled": True, "allowed_accounts": ["Sim101"]})
    armed = policy.normalise({"enabled": True, "dry_run": False, "allowed_accounts": ["Sim101"]})

    assert policy.verdict(disabled, []).startswith("orders DISABLED")
    assert policy.verdict(dry, []).startswith("DRY-RUN")
    assert policy.verdict(armed, []).startswith("ARMED")
    assert policy.verdict(armed, ["max_quantity: 0"]).startswith("REFUSED")


def test_cli_show_on_missing_file_says_so_and_exits_zero(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "policy.json"
    assert main(["guard", "show", "--policy", str(target)]) == 0
    out = capsys.readouterr().out
    assert "not present" in out
    assert "orders DISABLED" in out


def test_cli_show_on_a_broken_file_exits_usage(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "policy.json"
    target.write_text(json.dumps({"enabled": True, "max_quantity": "viel"}), encoding="utf-8")

    assert main(["guard", "show", "--policy", str(target)]) == 1
    out = capsys.readouterr().out
    assert "REFUSED" in out
    assert "max_quantity: expected a number" in out


def test_cli_write_enables_as_a_dry_run(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "policy.json"

    assert main(["guard", "write", "--policy", str(target), "--account", "Sim101", "--enable"]) == 0
    capsys.readouterr()
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document == {
        "allowed_accounts": ["Sim101"],
        "dry_run": True,
        "enabled": True,
        "max_notional": 5000,
        "max_orders_per_minute": 20,
        "max_quantity": 5,
        "schema": 1,
        "sim_only": True,
    }

    assert main(["guard", "write", "--policy", str(target), "--no-dry-run"]) == 0
    capsys.readouterr()
    assert json.loads(target.read_text(encoding="utf-8"))["dry_run"] is False
    assert json.loads(target.read_text(encoding="utf-8"))["allowed_accounts"] == ["Sim101"], "unchanged by a later write"


def test_cli_write_refuses_to_arm_without_an_account(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "policy.json"

    assert main(["guard", "write", "--policy", str(target), "--enable"]) == 1
    err = capsys.readouterr().err
    assert "allowed_accounts" in err
    assert not target.exists()


def test_cli_show_json_carries_the_problems(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "policy.json"
    target.write_text(json.dumps({"max_notional": -1}), encoding="utf-8")

    assert main(["guard", "show", "--policy", str(target), "--json"]) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["problems"]
    assert document["exists"] is True
    assert document["policy"]["dry_run"] is True
