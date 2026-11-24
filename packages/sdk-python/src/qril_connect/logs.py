"""The event log: JSON lines, redacted before they are written, bounded on disk.

A log is the one artefact that turns "it did not work" into a diagnosis — and the one artefact
that leaks. Three decisions follow from that tension:

1. **Redaction happens on write, not on read.** A log that holds the token and is redacted by the
   viewer is a file with the token in it. The writer replaces the token value, the home directory
   and any configured root before the line reaches the disk, and a field whose *name* sounds like a
   secret (`token`, `password`, `credential`, …) is dropped without ever looking at its value —
   so a caller cannot leak one by forgetting to pass it in.
2. **The file is bounded.** Rotation is by size with a fixed number of files, because an
   unbounded log on a trading host fills the disk and takes the trading down with it.
3. **A damaged line is data, not a crash.** A process killed mid-write leaves half a line; the
   reader counts it as `malformed` and keeps going. A log viewer that dies on a truncated log is
   useless exactly when it is needed.

The log carries events and counts — never a price, never a dataset row. `export.finished` records
how many rows were written, not which ones.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
from typing import Any

DEFAULT_MAX_BYTES = 1_000_000
DEFAULT_KEEP = 5
LOG_NAME = "agent.log"
READ_CHUNK_BYTES = 512 * 1024
MAX_LIMIT = 5000
LEVELS = ("debug", "info", "warning", "error")
_ORDER = {name: index for index, name in enumerate(LEVELS)}
#: A field whose name matches one of these never carries a value into the log, whatever it holds.
SECRET_FIELD_MARKERS = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "apikey",
    "api_key",
    "account_number",
    "accountnumber",
)
REDACTED_FIELD = "***REDACTED***"
MALFORMED = "malformed"


def state_root() -> pathlib.Path:
    """Same resolver as the configuration: one state root, not three."""
    from . import config

    return config.state_root()


def logs_dir(state_root_override: pathlib.Path | str | None = None) -> pathlib.Path:
    root = pathlib.Path(state_root_override) if state_root_override else state_root()
    return pathlib.Path(root) / "logs"


def parse_level(name: str) -> str:
    lowered = str(name).strip().lower()
    if lowered not in _ORDER:
        raise ValueError(f"'{name}' is not a log level; use one of {', '.join(LEVELS)}")
    return lowered


def _secretish(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in SECRET_FIELD_MARKERS)


class EventLog:
    """Append-only writer. Cheap enough to construct per command, safe to ignore when disabled."""

    def __init__(
        self,
        directory: pathlib.Path | str | None = None,
        *,
        level: str = "info",
        max_bytes: int = DEFAULT_MAX_BYTES,
        keep: int = DEFAULT_KEEP,
        secrets: list[str] | None = None,
        roots: list[pathlib.Path] | None = None,
    ) -> None:
        self.directory = logs_dir(directory)
        self.level = parse_level(level)
        self.max_bytes = max(1024, int(max_bytes))
        self.keep = max(1, int(keep))
        self.secrets = [item for item in (secrets or []) if item]
        self.roots = [pathlib.Path(item) for item in (roots or [])]
        self.path = self.directory / LOG_NAME

    # -- writing ---------------------------------------------------------------------------

    def emit(self, level: str, event: str, message: str = "", **fields: Any) -> dict[str, Any] | None:
        """Write one event. Returns the record that was written, or None when filtered out."""
        level = parse_level(level)
        if _ORDER[level] < _ORDER[self.level]:
            return None
        record: dict[str, Any] = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "level": level,
            "event": str(event),
            "message": self._clean(str(message)),
        }
        clean_fields: dict[str, Any] = {}
        for name, value in fields.items():
            if _secretish(name):
                clean_fields[name] = REDACTED_FIELD
            elif isinstance(value, str):
                clean_fields[name] = self._clean(value)
            else:
                clean_fields[name] = value
        if clean_fields:
            record["fields"] = clean_fields
        line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed(len(line.encode("utf-8")))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            # A log that cannot be written must never take the command down with it: the export
            # is the work, the log is the record of it.
            return None
        return record

    def debug(self, event: str, message: str = "", **fields: Any) -> dict[str, Any] | None:
        return self.emit("debug", event, message, **fields)

    def info(self, event: str, message: str = "", **fields: Any) -> dict[str, Any] | None:
        return self.emit("info", event, message, **fields)

    def warning(self, event: str, message: str = "", **fields: Any) -> dict[str, Any] | None:
        return self.emit("warning", event, message, **fields)

    def error(self, event: str, message: str = "", **fields: Any) -> dict[str, Any] | None:
        return self.emit("error", event, message, **fields)

    def _clean(self, text: str) -> str:
        from .diagnostics import redact

        cleaned, _ = redact(text, secrets=self.secrets, roots=self.roots)
        return cleaned

    def _rotate_if_needed(self, incoming: int) -> None:
        try:
            size = self.path.stat().st_size
        except OSError:
            return
        if size + incoming <= self.max_bytes:
            return
        # agent.log -> agent.1.log -> … ; the oldest falls off. `keep` counts files, so a keep
        # of 1 means "truncate instead of rotate".
        if self.keep == 1:
            self.path.unlink(missing_ok=True)
            return
        oldest = self.directory / f"agent.{self.keep - 1}.log"
        oldest.unlink(missing_ok=True)
        for index in range(self.keep - 2, 0, -1):
            source = self.directory / f"agent.{index}.log"
            if source.exists():
                source.replace(self.directory / f"agent.{index + 1}.log")
        self.path.replace(self.directory / "agent.1.log")


def log_files(directory: pathlib.Path | str | None = None) -> list[pathlib.Path]:
    """Newest first. Sorted by rotation index, not by mtime: an mtime can be a copy."""
    root = logs_dir(directory)
    if not root.is_dir():
        return []
    files: list[pathlib.Path] = []
    current = root / LOG_NAME
    if current.exists():
        files.append(current)
    index = 1
    while True:
        candidate = root / f"agent.{index}.log"
        if not candidate.exists():
            break
        files.append(candidate)
        index += 1
    return files


def _tail_lines(path: pathlib.Path, max_lines: int) -> list[str]:
    """Last lines of a file without loading it: read a bounded chunk from the end."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > READ_CHUNK_BYTES:
                handle.seek(size - READ_CHUNK_BYTES)
                chunk = handle.read()
                # The chunk starts mid-line; drop that fragment rather than parse half a record.
                chunk = chunk.split(b"\n", 1)[1] if b"\n" in chunk else b""
            else:
                chunk = handle.read()
    except OSError:
        return []
    lines = chunk.decode("utf-8", "replace").splitlines()
    return lines[-max_lines:] if max_lines > 0 else lines


def read_events(
    directory: pathlib.Path | str | None = None,
    *,
    limit: int = 200,
    level: str | None = None,
    event: str | None = None,
) -> dict[str, Any]:
    """The tail of the log, oldest first, plus what could not be parsed.

    `level` filters **at or above** that severity (the usual meaning); `event` matches exactly.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    floor = _ORDER[parse_level(level)] if level else None
    files = log_files(directory)
    events: list[dict[str, Any]] = []
    malformed = 0
    scanned = 0
    exhausted = True
    wanted = max(limit * 4, 200)
    # Newest file first, but the answer is chronological: collect, then prepend per file.
    for path in files:
        lines = _tail_lines(path, wanted)
        scanned += len(lines)
        if len(lines) >= wanted:
            exhausted = False
        file_events: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not isinstance(record, dict) or "level" not in record or "event" not in record:
                malformed += 1
                continue
            if floor is not None and _ORDER.get(str(record.get("level")), -1) < floor:
                continue
            if event is not None and record.get("event") != event:
                continue
            file_events.append(record)
        events = file_events + events
        if len(events) >= limit:
            break
    truncated = len(events) > limit
    return {
        "directory": str(logs_dir(directory)),
        "files": [str(path.name) for path in files],
        "events": events[-limit:],
        "count": min(len(events), limit),
        "malformed_lines": malformed,
        "scanned_lines": scanned,
        "truncated": truncated or not exhausted,
        "filters": {"level": level, "event": event, "limit": limit},
    }


def summarize(events: list[dict[str, Any]], *, top_events: int = 10) -> dict[str, Any]:
    """Counts only: deterministic for the same log, and safe to attach to a bundle."""
    by_level = dict.fromkeys(LEVELS, 0)
    by_event: dict[str, int] = {}
    first: str | None = None
    last: str | None = None
    for record in events:
        by_level[str(record.get("level"))] = by_level.get(str(record.get("level")), 0) + 1
        name = str(record.get("event"))
        by_event[name] = by_event.get(name, 0) + 1
        stamp = record.get("ts")
        if isinstance(stamp, str):
            first = stamp if first is None or stamp < first else first
            last = stamp if last is None or stamp > last else last
    ranked = sorted(by_event.items(), key=lambda item: (-item[1], item[0]))[:top_events]
    return {
        "entries": len(events),
        "by_level": by_level,
        "by_event": dict(ranked),
        "first_ts": first,
        "last_ts": last,
    }


def render(report: dict[str, Any]) -> list[str]:
    lines = [f"log {report['directory']}  ({len(report['files'])} file(s))"]
    if not report["files"]:
        lines.append("  no log file: nothing has been logged in this state directory yet")
    for record in report["events"]:
        message = record.get("message") or ""
        stamp = str(record.get("ts") or "")[:23].replace("T", " ")
        lines.append(f"  {stamp}  {str(record.get('level')).upper():<7} {record.get('event'):<24} {message}")
        for name, value in sorted((record.get("fields") or {}).items()):
            lines.append(f"      {name}={value}")
    if report["malformed_lines"]:
        lines.append(f"  {report['malformed_lines']} damaged line(s) skipped — a write was cut off mid-line")
    if report["truncated"]:
        lines.append(f"  showing the newest {report['count']} entries; older ones are not shown")
    return lines


def default_secrets() -> list[str]:
    """The API token, if this installation has one — read to be redacted, never to be printed."""
    from .api import TOKEN_ENV, default_token_path

    values: list[str] = []
    from_env = os.environ.get(TOKEN_ENV)
    if from_env:
        values.append(from_env)
    path = default_token_path()
    try:
        if path.exists():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                values.append(value)
    except OSError:
        pass
    return values


def open_log(level: str = "info", *, keep: int | None = None, roots: list[pathlib.Path] | None = None) -> EventLog:
    """The writer a command uses: default level from the configuration, token always redacted."""
    from . import config

    values = config.effective()
    return EventLog(
        level=level or values["log_level"],
        keep=int(values["log_keep"] if keep is None else keep),
        secrets=default_secrets(),
        roots=[path for path in (roots or []) if path is not None],
    )


__all__ = [
    "DEFAULT_KEEP",
    "DEFAULT_MAX_BYTES",
    "LEVELS",
    "LOG_NAME",
    "EventLog",
    "default_secrets",
    "log_files",
    "logs_dir",
    "open_log",
    "parse_level",
    "read_events",
    "render",
    "state_root",
    "summarize",
]
