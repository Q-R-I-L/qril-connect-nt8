"""The order policy file — the one place that says whether an order may leave.

Why this is a file and not a flag: the write path is the only part of this product that can
lose money, and a decision like that must be reviewable after the fact. A file has a path, a
content hash and a diff; a command-line flag has none of those.

Rules, in the same spirit as `config.py`:

1. **Fail-closed is the default, twice over.** No file, an unreadable file, an unknown key or a
   wrong type all mean `OrderGuardPolicy.FailClosed()` on the C# side: orders disabled *and*
   nothing to send to. A typo cannot arm the order path.
2. **Unknown keys are errors.** A misspelled `max_notional` that is quietly ignored is a limit
   the operator believes in and does not have.
3. **`dry_run` is on unless it is switched off in writing.** An enabled policy without it stays
   a simulation — arming the order path takes two deliberate statements, not one.
4. **The canonical form is defined here and the evaluator reads it.** `write()` produces the
   bytes; `packages/core/OrderGateway.cs` parses exactly these keys; the file in
   `packages/data-contracts/policies/` is the shared fixture between the two languages.
5. **Mode 0600.** The file names accounts, and it decides whether money moves.

This module never talks to NinjaTrader and never sends anything. It writes and checks a file.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
from typing import Any

from .config import state_root

#: Path override for the policy file, read by the agent *and* written here.
POLICY_ENV = "QRCONNECT_POLICY"

#: Schema version of the file. A different number is an error, not an invitation.
SCHEMA_VERSION = 1

DEFAULTS: dict[str, Any] = {
    "schema": SCHEMA_VERSION,
    "enabled": False,
    "dry_run": True,
    "sim_only": True,
    "allowed_accounts": [],
    "max_quantity": 5,
    "max_notional": 5000,
    "max_orders_per_minute": 20,
}

HELP: dict[str, str] = {
    "schema": "file format version; this build writes and reads 1",
    "enabled": "true arms the order path; false refuses every order before it is considered",
    "dry_run": "true judges and logs a would-send, but nothing leaves; false actually sends",
    "sim_only": "true refuses any account that is not a simulation account",
    "allowed_accounts": "accounts orders may be sent to; an empty list allows none",
    "max_quantity": "largest quantity per order; a flatten above it is refused, never split",
    "max_notional": "quantity x price limit; 0 means no notional limit (the quantity limit still applies)",
    "max_orders_per_minute": "rate limit of accepted orders; 0 disables the rate limit",
}

#: Key order in the canonical file — sorted, so a diff is readable.
KEYS = tuple(sorted(DEFAULTS))


class PolicyError(Exception):
    """The policy file cannot be used at all (unreadable, not JSON, not an object)."""


def default_policy_path() -> pathlib.Path:
    """Where the policy lives when nothing names a path: the tool state root."""
    override = os.environ.get(POLICY_ENV)
    if override:
        return pathlib.Path(override).expanduser()
    return state_root() / "policy.json"


def _problem_bool(key: str, value: Any) -> str | None:
    if not isinstance(value, bool):
        return f"{key}: expected true or false, got {type(value).__name__}"
    return None


def _problem_number(key: str, value: Any, *, positive: bool) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"{key}: expected a number, got {type(value).__name__}"
    if positive and value <= 0:
        return f"{key}: {value} must be greater than 0"
    if not positive and value < 0:
        return f"{key}: {value} must not be negative"
    return None


def _problem_int(key: str, value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return f"{key}: expected an integer, got {type(value).__name__}"
    if value < 0:
        return f"{key}: {value} must not be negative"
    return None


def _problem_accounts(key: str, value: Any) -> str | None:
    if not isinstance(value, list):
        return f"{key}: expected a list of account ids, got {type(value).__name__}"
    for item in value:
        if not isinstance(item, str) or not item.strip():
            return f"{key}: every entry must be a non-empty string, got {item!r}"
    return None


VALIDATORS = {
    "schema": lambda key, value: None
    if (not isinstance(value, bool) and isinstance(value, int) and value == SCHEMA_VERSION)
    else f"{key}: this build only understands {SCHEMA_VERSION}, got {value!r}",
    "enabled": _problem_bool,
    "dry_run": _problem_bool,
    "sim_only": _problem_bool,
    "allowed_accounts": _problem_accounts,
    "max_quantity": lambda key, value: _problem_number(key, value, positive=True),
    "max_notional": lambda key, value: _problem_number(key, value, positive=False),
    "max_orders_per_minute": _problem_int,
}


def check(values: dict[str, Any]) -> list[str]:
    """Every reason this policy would not be accepted, in a stable order."""
    problems: list[str] = []
    for key in sorted(values):
        if key not in VALIDATORS:
            problems.append(f"{key}: unknown key; this build understands {', '.join(KEYS)}")
            continue
        problem = VALIDATORS[key](key, values[key])
        if problem:
            problems.append(problem)

    # "on, but for nobody" is a configuration mistake, not a state: the guard would refuse every
    # order and the operator would look for the reason in NinjaTrader instead of here.
    if not problems and values.get("enabled") and not values.get("allowed_accounts"):
        problems.append("enabled: true without allowed_accounts — every order would be refused")
    return problems


def normalise(values: dict[str, Any]) -> dict[str, Any]:
    """Fill the declared defaults and canonicalise what is canonicalisable.

    Values that do not have the expected type are passed through **unchanged**: `check()` has to
    see the mistake in order to refuse the file. A normaliser that quietly dropped
    `"allowed_accounts": ""` would turn a broken policy into a valid one with no accounts — which
    is fail-closed, but silently, and the operator would never learn what was wrong. Unknown keys
    are kept for the same reason.
    """
    merged: dict[str, Any] = dict(DEFAULTS)
    merged.update(values)

    accounts = merged.get("allowed_accounts")
    if isinstance(accounts, list) and all(isinstance(item, str) and item.strip() for item in accounts):
        seen: list[str] = []
        for account in accounts:
            name = account.strip()
            if name not in seen:
                seen.append(name)
        merged["allowed_accounts"] = sorted(seen, key=lambda name: name.lower())

    # 5.0 and 5 must produce the same bytes, or two writers of the same policy disagree.
    for key in ("max_quantity", "max_notional"):
        value = merged.get(key)
        if isinstance(value, float) and value.is_integer():
            merged[key] = int(value)
    return merged


def canonical_bytes(values: dict[str, Any]) -> bytes:
    """The exact bytes `write()` puts on disk: sorted keys, two spaces, one trailing newline."""
    merged = normalise(values)
    problems = check(merged)
    if problems:
        raise PolicyError("; ".join(problems))
    return (json.dumps({key: merged[key] for key in KEYS}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def read(path: pathlib.Path | None = None) -> tuple[dict[str, Any], list[str], str]:
    """Return the policy, the problems, and the path that was consulted.

    A missing file is not an error: it means the fail-closed defaults, and the caller says so.
    A file that is not JSON, or not an object, raises `PolicyError` — there is nothing a user
    could recognise as their own policy to fall back to.
    """
    target = pathlib.Path(path).expanduser() if path else default_policy_path()
    if not target.exists():
        return normalise({}), [], str(target)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"{target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyError(f"{target}: the file must hold a JSON object, got {type(raw).__name__}")

    merged = normalise(raw)
    return merged, check(merged), str(target)


def write(path: pathlib.Path | None, values: dict[str, Any]) -> pathlib.Path:
    """Write the canonical policy, mode 0600, creating the directory if needed."""
    target = pathlib.Path(path).expanduser() if path else default_policy_path()
    payload = canonical_bytes(values)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    with contextlib.suppress(OSError):
        # Windows has no POSIX mode; the file still exists and the caller may check the ACL.
        target.chmod(0o600)
    return target


def render(policy: dict[str, Any], path: str, problems: list[str], *, exists: bool = True) -> list[str]:
    """One line per key: value and what the key means, plus what the guard would do."""
    lines = [f"policy {path}  ({'found' if exists else 'not present, fail-closed defaults apply'})"]
    for key in KEYS:
        value = policy.get(key)
        if isinstance(value, list):
            shown = ", ".join(value) if value else "—"
        elif isinstance(value, bool):
            shown = "true" if value else "false"
        else:
            shown = "—" if value is None else str(value)
        lines.append(f"  {key:<22} {shown:<28} {HELP[key]}")

    decided = verdict(policy, problems)
    lines.append("")
    lines.append(decided)
    for problem in problems:
        lines.append(f"  {problem}")
    return lines


def verdict(policy: dict[str, Any], problems: list[str]) -> str:
    if problems:
        return f"REFUSED — {len(problems)} problem(s); the guard runs fail-closed"
    if not policy.get("enabled"):
        return "orders DISABLED — the guard refuses every order (fail-closed)"
    if policy.get("dry_run"):
        return "DRY-RUN — orders are judged and logged, nothing is sent"
    return "ARMED — orders that pass every rule are sent"


def from_arguments(
    base: dict[str, Any],
    *,
    enabled: bool | None = None,
    dry_run: bool | None = None,
    sim_only: bool | None = None,
    accounts: list[str] | None = None,
    max_quantity: float | None = None,
    max_notional: float | None = None,
    max_orders_per_minute: int | None = None,
) -> dict[str, Any]:
    """Apply command-line values on top of an existing policy, changing only what was named."""
    merged = normalise(base)
    for key, value in (
        ("enabled", enabled),
        ("dry_run", dry_run),
        ("sim_only", sim_only),
        ("max_quantity", max_quantity),
        ("max_notional", max_notional),
        ("max_orders_per_minute", max_orders_per_minute),
    ):
        if value is not None:
            merged[key] = value
    if accounts is not None:
        merged["allowed_accounts"] = list(accounts)
    return normalise(merged)


__all__ = [
    "DEFAULTS",
    "HELP",
    "KEYS",
    "POLICY_ENV",
    "SCHEMA_VERSION",
    "PolicyError",
    "canonical_bytes",
    "check",
    "default_policy_path",
    "from_arguments",
    "normalise",
    "read",
    "render",
    "verdict",
    "write",
]
