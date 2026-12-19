"""Support bundle: enough to diagnose, nothing to leak.

A support bundle is the one artefact a user is asked to attach to a public issue. That makes it the
most dangerous file this package writes: it leaves the machine, it is pasted into a browser, and it
is read by strangers. Three rules, in order of importance:

1. **Nothing secret leaves, ever.** The API token is replaced by `***TOKEN***`, and the file is
   scanned after redaction — a count of zero replacements where one was expected is a failure, not
   a pass. The bundle contains no credentials, no environment dump, no dataset contents.
2. **Paths are the only personal data here, and they are cut.** A user name in
   `/home/alice/…` or `C:\\Users\\alice\\…` identifies a person; the bundle keeps the basename and
   replaces the directory.
3. **It is reproducible.** No timestamp, fixed ZIP entry dates: two bundles from the same
   installation are byte-identical, so a maintainer can tell "the bundle changed" from "the state
   changed". The file's name carries the date instead.

The bundle is metadata only: dataset names, counts, statuses, job states, the doctor output. Not
one row of market data — a support bundle that carries prices is a data-distribution problem.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import platform
import re
import sys
import zipfile
from typing import Any

from . import __version__
from . import config as config_module
from . import resources as resources_module
from .jobs import JobStore, describe
from .logs import logs_dir, read_events, summarize
from .model import SCHEMA_VERSION, QcError

TOKEN_PLACEHOLDER = "***TOKEN***"
PATH_PLACEHOLDER = "<path>"
HOME_PLACEHOLDER = "~"
MEMBER_LIMIT = 500
ZIP_DATE = (1980, 1, 1, 0, 0, 0)  # the earliest date a ZIP can express: fixed, so bytes are stable


class RedactionError(QcError):
    """The scan found a secret after redaction. Writing the bundle would be the bug."""


WINDOWS_PROFILE = re.compile(r"[A-Za-z]:\\+Users\\+[^\\/\"]+", re.IGNORECASE)
POSIX_HOME = re.compile(r"/(?:home|Users)/[^/\"\s]+")


def _zoneinfo_check() -> tuple[str, bool, str]:
    """Can a real IANA zone be loaded, not just the `zoneinfo` module imported?

    `find_spec("zoneinfo")` is always true — it is stdlib. On Windows the stdlib has no
    time-zone database; loading any zone raises `ZoneInfoNotFoundError` until the `tzdata`
    package is installed. The old check said ok on a machine where `qrconnect demo` failed
    one line later (measured 2026-12-19 on a fresh Windows Server 2025 profile).
    """
    import importlib.metadata
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo("America/Chicago")
    except ZoneInfoNotFoundError:
        return ("zoneinfo", False, "no IANA zone loads - install tzdata (required on Windows)")
    try:
        version = importlib.metadata.version("tzdata")
    except importlib.metadata.PackageNotFoundError:
        return ("zoneinfo", True, "system tz database")
    return ("zoneinfo", True, f"tzdata {version}")


def doctor_lines(root: pathlib.Path | None = None) -> list[str]:
    """What this installation can and cannot do. Evidence, not marketing."""
    import importlib.util

    lines: list[str] = []
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python >= 3.10", sys.version_info >= (3, 10), platform.python_version()))
    checks.append(
        (
            "pyarrow",
            importlib.util.find_spec("pyarrow") is not None,
            getattr(__import__("pyarrow"), "__version__", "missing"),
        )
    )
    checks.append(_zoneinfo_check())
    if root is not None:
        checks.append(("dataset root exists", root.is_dir(), str(root)))
    lines.append(f"qril-connect {__version__}  schema {SCHEMA_VERSION}")
    for name, ok, detail in checks:
        lines.append(f"  [{'ok' if ok else 'MISSING'}] {name:<20} {detail}")
    lines.append("")
    lines.append("not released in this build: the NT8 add-on's live run, the .ncd reader,")
    lines.append("exact-tick live streaming, and the browser control centre stays read-only")
    lines.append("(write paths are the API: POST /v1/jobs, POST /v1/orders behind the policy file).")
    lines.append("See KNOWN_LIMITATIONS.md.")
    return lines


def _token_to_redact(token_file: pathlib.Path | None) -> str | None:
    """The token value, from the environment or the file — never printed, only counted."""
    from .api import TOKEN_ENV, default_token_path

    from_env = os.environ.get(TOKEN_ENV)
    if from_env:
        return from_env
    path = pathlib.Path(token_file) if token_file else default_token_path()
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        return value or None
    return None


def redact(
    text: str, *, secrets: list[str], roots: list[pathlib.Path]
) -> tuple[str, dict[str, int]]:
    """Replace secrets and identifying paths. Returns the text and a count per rule."""
    counts = {"token": 0, "home": 0, "root": 0, "profile": 0}
    for secret in secrets:
        if secret and secret in text:
            counts["token"] += text.count(secret)
            text = text.replace(secret, TOKEN_PLACEHOLDER)

    home = str(pathlib.Path.home())
    for prefix, placeholder, key in (
        (home, HOME_PLACEHOLDER, "home"),
        *[(str(root), PATH_PLACEHOLDER, "root") for root in roots],
    ):
        if prefix and prefix != "/" and prefix in text:
            counts[key] += text.count(prefix)
            text = text.replace(prefix, placeholder)

    text, profile_hits = WINDOWS_PROFILE.subn("%USERPROFILE%", text)
    counts["profile"] += profile_hits
    # A remaining POSIX home path is a different user's, or one this process cannot resolve; it is
    # still a person's name, so it goes too.
    text, home_hits = POSIX_HOME.subn("/home/<user>", text)
    counts["home"] += home_hits
    return text, counts


def _dataset_view(root: pathlib.Path | None, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Dataset metadata only: names, counts, statuses. No rows, no schema files."""
    if root is None or not root.exists():
        return [], False
    entries: list[dict[str, Any]] = []
    for path in sorted(root.iterdir()):
        if not path.is_dir():
            continue
        manifest = path / "manifest.json"
        entry: dict[str, Any] = {"name": path.name, "has_manifest": manifest.exists()}
        if manifest.exists():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except ValueError:
                entries.append({**entry, "manifest": "unreadable"})
                continue
            entry.update(
                {
                    "dataset_id": data.get("dataset_id"),
                    "schema_version": data.get("schema_version"),
                    "export_status": data.get("export_status"),
                    "instrument": data.get("instrument"),
                    "timestamp_semantics": data.get("timestamp_semantics"),
                    "counts": data.get("counts"),
                    "coverage": data.get("coverage"),
                    "source_kind": (data.get("source") or {}).get("kind"),
                    "source_files": (data.get("source") or {}).get("source_files"),
                    "file_count": len(data.get("files") or []),
                }
            )
        quality = path / "quality_report.json"
        if quality.exists():
            try:
                entry["quality_status"] = json.loads(quality.read_text(encoding="utf-8")).get(
                    "summary", {}
                ).get("status")
            except ValueError:
                entry["quality_status"] = "unreadable"
        entries.append(entry)
    truncated = len(entries) > limit
    return entries[:limit], truncated


def _job_view(state_dir: pathlib.Path | None, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Job metadata with basenames only: the queue's paths are the user's paths."""
    if state_dir is None or not (state_dir / "jobs").exists():
        return [], False
    jobs = JobStore(state_dir).jobs()
    views: list[dict[str, Any]] = []
    for job in jobs[:limit]:
        view = describe(job)
        view["source"] = pathlib.Path(view["source"]).name if view.get("source") else None
        view["out"] = pathlib.Path(view["out"]).name if view.get("out") else None
        view["error"] = view.get("error")
        views.append(view)
    return views, len(jobs) > limit


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _tool_state_root(state_dir: pathlib.Path | None) -> pathlib.Path | None:
    """`--state` names the job queue; its parent is the tool state that holds logs/ and config.json."""
    if state_dir is None:
        return None
    return state_dir.parent if state_dir.name == "jobs" else state_dir


def build_bundle(
    out: pathlib.Path,
    *,
    dataset_root: pathlib.Path | None = None,
    state_dir: pathlib.Path | None = None,
    token_file: pathlib.Path | None = None,
    limit: int = MEMBER_LIMIT,
    log_limit: int = 500,
) -> dict[str, Any]:
    """Write the bundle and return its summary (member names, sizes, redaction counts)."""
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    datasets, datasets_truncated = _dataset_view(dataset_root, limit)
    jobs, jobs_truncated = _job_view(state_dir, limit)
    secrets = [s for s in [_token_to_redact(token_file)] if s]
    roots = [path for path in (dataset_root, state_dir) if path is not None]
    tool_state = _tool_state_root(state_dir)
    # Deterministic by construction: no clock and no process measurement in these two members.
    # The bundle excludes the file it is about to write: a bundle that counts itself can never be
    # byte-identical to the next one.
    resource_digest = resources_module.digest(dataset_root, state_root=tool_state, exclude=[out])
    config_report = config_module.resolve()
    log_report = read_events(logs_dir(tool_state), limit=log_limit)
    log_digest = {
        "directory": log_report["directory"],
        "files": log_report["files"],
        "summary": summarize(log_report["events"]),
        "malformed_lines": log_report["malformed_lines"],
        "truncated": log_report["truncated"],
        # The last error, if any: one message is often the whole answer, and it is redacted like
        # everything else. Not the whole log — a bundle is metadata, not a transcript.
        "last_error": next(
            (record for record in reversed(log_report["events"]) if record.get("level") == "error"),
            None,
        ),
    }

    raw_members: dict[str, str] = {
        "doctor.txt": "\n".join(doctor_lines(dataset_root)) + "\n",
        "datasets.json": json.dumps(
            {"datasets": datasets, "truncated": datasets_truncated, "limit": limit},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        "jobs.json": json.dumps(
            {"jobs": jobs, "truncated": jobs_truncated, "limit": limit},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        "config.json": json.dumps(config_report, indent=2, sort_keys=True) + "\n",
        "resources.json": json.dumps(resource_digest, indent=2, sort_keys=True) + "\n",
        "logs.json": json.dumps(log_digest, indent=2, sort_keys=True) + "\n",
    }

    members: dict[str, bytes] = {}
    total = {"token": 0, "home": 0, "root": 0, "profile": 0}
    for name, text in raw_members.items():
        cleaned, counts = redact(text, secrets=secrets, roots=roots)
        for key, value in counts.items():
            total[key] += value
        members[name] = cleaned.encode("utf-8")

    redaction_report = {
        "rules": {
            "token": "the API token value, wherever it appeared",
            "home": "the user's home directory",
            "root": "the dataset or job state directory",
            "profile": "a Windows user profile path",
        },
        "counts": total,
        "must_be_zero": [] if secrets else ["token"],
        "note": (
            "a token count of zero is expected only when no token exists; with a token present, "
            "zero means the scan found nothing and is still reported, not assumed"
        ),
    }
    redaction_text, extra = redact(
        json.dumps(redaction_report, indent=2, sort_keys=True) + "\n", secrets=secrets, roots=roots
    )
    members["redactions.json"] = redaction_text.encode("utf-8")

    bundle: dict[str, Any] = {
        "tool": "qril-connect",
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "reproducible": True,
        "note": (
            "metadata only: no market data, no credentials, no environment dump. Paths and the "
            "API token are redacted; see redactions.json for what was replaced."
        ),
        "contains": {name: {"bytes": len(data), "sha256": _sha256(data)} for name, data in sorted(members.items())},
        "redactions": total,
    }
    bundle_text, counts = redact(
        json.dumps(bundle, indent=2, sort_keys=True) + "\n", secrets=secrets, roots=roots
    )
    members["bundle.json"] = bundle_text.encode("utf-8")

    # Scan what is about to be written, not what was meant to be written. Redaction is a
    # transformation; only the bytes prove it worked.
    for secret in secrets:
        for name, data in members.items():
            if secret.encode() in data:
                raise RedactionError(
                    f"refusing to write the bundle: {name} still contains the API token after "
                    "redaction. This is a bug in the redaction, not in the data"
                )

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(members):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, members[name])

    return {
        "path": str(out.resolve()),
        "members": sorted(members),
        "bytes": out.stat().st_size,
        "datasets": len(datasets),
        "jobs": len(jobs),
        "log_entries": log_digest["summary"]["entries"],
        "config_problems": len(config_report["problems"]),
        "redactions": total,
        "secrets_present": bool(secrets),
        "profile_redactions": extra.get("profile", 0),
    }


__all__ = ["build_bundle", "doctor_lines", "redact"]
