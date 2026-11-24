"""One configuration file, a declared key set, and a verdict — never a silent default.

Why a file at all: the agent used to take everything on the command line, which is fine for one
invocation and wrong for a control centre that has to show *the* effective port, *the* dataset
root, *the* log level. A settings page that lists command-line flags is not a settings page.

Rules that make this file trustworthy:

1. **Unknown keys are errors, not ignored keys.** A typo in `log_level` that is silently dropped
   is worse than no configuration at all: the user believes they changed something.
2. **Every value is type-checked, range-checked and explained.** `"port": "8765"` and
   `"port": true` are both refused; `true` is an `int` in Python, and a port of 1 is a bug.
3. **Nothing secret belongs here.** A token *file path* may be named; a token value never.
4. **Precedence is stated, not guessed:** command line > environment > file > built-in default,
   and `qrconnect config show` names the source of every value it prints.
5. **A missing file is not an error.** No file means the defaults, and the check says so.

Only keys this build actually honours are declared. A key that is accepted and then ignored would
be the configuration equivalent of a fabricated number.
"""

from __future__ import annotations

import json
import os
import pathlib
from typing import Any

from .jobs import default_state_dir

#: Path of the configuration file when it is not named explicitly.
CONFIG_ENV = "QRCONNECT_CONFIG"
#: The tool state root (logs/, config.json). `QRCONNECT_JOBS` still names the queue itself.
STATE_ENV = "QRCONNECT_STATE"
#: Overrides only the log level; the file cannot express "this run only".
LOG_LEVEL_ENV = "QRCONNECT_LOG_LEVEL"

LOG_LEVELS = ("debug", "info", "warning", "error")

DEFAULTS: dict[str, Any] = {
    "dataset_root": None,
    "state_dir": None,
    "log_level": "info",
    "log_keep": 5,
    "api_port": 8765,
    "addon_pipe": "qril-connect",
}

HELP: dict[str, str] = {
    "dataset_root": "directory holding datasets (absolute path); --root still wins",
    "state_dir": "tool state root for logs and configuration (absolute path); jobs live below it",
    "log_level": "debug | info | warning | error — what the event log records",
    "log_keep": "how many rotated log files to keep, 1..50",
    "api_port": "port of the loopback control centre, 1024..65535",
    "addon_pipe": "named pipe of the NT8 add-on (a name, not a path)",
}


class ConfigError(Exception):
    """The configuration file cannot be used at all (unreadable, not JSON, not an object)."""


def state_root() -> pathlib.Path:
    """The tool's state directory — the one that holds `jobs/` and `logs/`.

    `QRCONNECT_JOBS` points at the job queue itself; its parent is the tool state root. Keeping
    one resolver means the log directory cannot drift away from the queue directory.
    """
    override = os.environ.get(STATE_ENV)
    if override:
        return pathlib.Path(override).expanduser()
    jobs = default_state_dir()
    return jobs.parent if jobs.name == "jobs" else jobs


def default_config_path() -> pathlib.Path:
    override = os.environ.get(CONFIG_ENV)
    if override:
        return pathlib.Path(override).expanduser()
    return state_root() / "config.json"


def _problem_int(key: str, value: Any, low: int, high: int) -> str | None:
    # bool is an int subclass; `true` in a port field is a mistake, not the number 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return f"{key}: expected an integer, got {type(value).__name__}"
    if value < low or value > high:
        return f"{key}: {value} is outside {low}..{high}"
    return None


def _problem_path(key: str, value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{key}: expected a non-empty string path"
    if not pathlib.Path(value).expanduser().is_absolute():
        return f"{key}: '{value}' is relative; a relative path would mean a different directory per call"
    return None


def _problem_level(key: str, value: Any) -> str | None:
    if value not in LOG_LEVELS:
        return f"{key}: '{value}' is not one of {', '.join(LOG_LEVELS)}"
    return None


def _problem_pipe(key: str, value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{key}: expected a non-empty pipe name"
    if any(char in value for char in "/\\:"):
        return f"{key}: '{value}' looks like a path; the pipe is a name such as qril-connect"
    return None


VALIDATORS = {
    "dataset_root": _problem_path,
    "state_dir": _problem_path,
    "log_level": _problem_level,
    "log_keep": lambda key, value: _problem_int(key, value, 1, 50),
    "api_port": lambda key, value: _problem_int(key, value, 1024, 65535),
    "addon_pipe": _problem_pipe,
}


def read(path: pathlib.Path | None = None) -> tuple[dict[str, Any], list[str], str]:
    """Return the accepted values, the problems, and the path that was consulted.

    A missing file is `({}, [], path)` — the defaults, and a check that says "no file". A file that
    is not JSON, or not an object, raises `ConfigError`: there is nothing to fall back to that the
    user could recognise as their own configuration.
    """
    target = pathlib.Path(path).expanduser() if path else default_config_path()
    if not target.exists():
        return {}, [], str(target)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{target}: the file must hold a JSON object, got {type(raw).__name__}")

    values: dict[str, Any] = {}
    problems: list[str] = []
    for key in sorted(raw):
        if key not in VALIDATORS:
            problems.append(
                f"{key}: unknown key; this build understands {', '.join(sorted(VALIDATORS))}"
            )
            continue
        problem = VALIDATORS[key](key, raw[key])
        if problem:
            problems.append(problem)
            continue
        value = raw[key]
        values[key] = str(pathlib.Path(value).expanduser()) if key in ("dataset_root", "state_dir") else value
    return values, problems, str(target)


def _env_overrides() -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    level = os.environ.get(LOG_LEVEL_ENV)
    if level:
        overrides["log_level"] = level
    return overrides


def resolve(
    *, path: pathlib.Path | None = None, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Effective values with their source, for a page or a support bundle.

    A value from the environment that is itself invalid is reported as a problem, not quietly
    replaced: `QRCONNECT_LOG_LEVEL=loud` must not turn into `info` without a word.
    """
    from_file, problems, target = read(path)
    env = _env_overrides()
    cli = dict(overrides or {})
    values: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        if key in cli:
            values[key] = {"value": cli[key], "source": "argument"}
        elif key in env:
            problem = VALIDATORS[key](key, env[key])
            if problem:
                problems.append(f"{problem} (from {LOG_LEVEL_ENV})")
                values[key] = {"value": default, "source": "default"}
            else:
                values[key] = {"value": env[key], "source": "environment"}
        elif key in from_file:
            values[key] = {"value": from_file[key], "source": "file"}
        else:
            values[key] = {"value": default, "source": "default"}
    return {"path": target, "exists": bool(pathlib.Path(target).exists()), "values": values, "problems": problems}


def effective(
    *, path: pathlib.Path | None = None, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Plain key -> value, for code that just needs to run."""
    return {key: item["value"] for key, item in resolve(path=path, overrides=overrides)["values"].items()}


def render(resolved: dict[str, Any]) -> list[str]:
    """One line per key: value, source, and what the key means."""
    lines = [f"config {resolved['path']}  ({'found' if resolved['exists'] else 'not present, defaults apply'})"]
    for key in sorted(DEFAULTS):
        item = resolved["values"][key]
        shown = item["value"] if item["value"] is not None else "—"
        lines.append(f"  {key:<14} {shown!s:<28} [{item['source']}]  {HELP[key]}")
    if resolved["problems"]:
        lines.append("")
        lines.append(f"{len(resolved['problems'])} problem(s):")
        lines.extend(f"  {problem}" for problem in resolved["problems"])
    else:
        lines.append("")
        lines.append("no problems: every declared key is understood and in range")
    return lines


__all__ = [
    "CONFIG_ENV",
    "DEFAULTS",
    "HELP",
    "LOG_LEVELS",
    "STATE_ENV",
    "ConfigError",
    "default_config_path",
    "effective",
    "read",
    "render",
    "resolve",
    "state_root",
]
