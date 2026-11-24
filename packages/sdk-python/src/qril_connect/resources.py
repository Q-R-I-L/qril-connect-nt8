"""Measured consumption — this process, this disk, these exports.

The temptation in a "resources" page is to fill three tiles with plausible numbers. This module
does the opposite: every value is either measured by a named mechanism or `null` with the reason it
is missing. A page that prints `0 MB` because the platform would not say is a lie with a decimal
point in it.

Two rules keep the numbers comparable:

- **Peak and current are different fields.** Resident memory now and high-water mark since start
  answer different questions; collapsing them makes a regression invisible.
- **A bounded walk says what it did not see.** Disk usage stops at a file count and a deadline and
  reports `truncated` with the limits it used — "at least this much", never "this much".

Nothing here is part of a support bundle's live section: RSS and CPU seconds differ between two
runs, and a bundle that changes byte-wise for that reason cannot prove anything about state.
"""

from __future__ import annotations

import json
import os
import pathlib
import platform
import time
from collections.abc import Sequence
from typing import Any

DEFAULT_MAX_FILES = 20_000
DEFAULT_DEADLINE_SECONDS = 2.0


def _read_proc_status() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                values[name.strip()] = rest.strip()
    except OSError:
        return {}
    return values


def _kb(value: str | None) -> int | None:
    """`VmRSS:   123456 kB` -> bytes. Absent or unparsable stays None; nothing is assumed."""
    if not value:
        return None
    parts = value.split()
    try:
        return int(parts[0]) * 1024
    except (IndexError, ValueError):
        return None


def _posix_usage() -> dict[str, Any]:
    import resource

    status = _read_proc_status()
    rusage = resource.getrusage(resource.RUSAGE_SELF)
    try:
        open_files: int | None = len(os.listdir("/proc/self/fd"))
    except OSError:
        open_files = None
    threads: int | None
    try:
        threads = int(status.get("Threads", ""))
    except ValueError:
        threads = None
    # ru_maxrss is kilobytes on Linux, bytes on macOS. Saying which one was used is cheaper than
    # being wrong on one of them. The kernel's high-water mark can lag the current reading by a
    # few pages, so a peak below the current value is not reported as a peak.
    peak = int(rusage.ru_maxrss) * (1024 if platform.system() != "Darwin" else 1)
    current = _kb(status.get("VmRSS"))
    if current is not None and peak < current:
        peak = current
    return {
        "available": True,
        "mechanism": "procfs + getrusage",
        "rss_bytes": _kb(status.get("VmRSS")),
        "peak_rss_bytes": peak,
        "cpu_user_seconds": round(float(rusage.ru_utime), 3),
        "cpu_system_seconds": round(float(rusage.ru_stime), 3),
        "threads": threads,
        "open_files": open_files,
        "missing": {},
    }


def _windows_usage() -> dict[str, Any]:
    """psapi for memory, kernel32 for CPU time. Not exercised on a Windows host by this release."""
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    windll = ctypes.WinDLL  # type: ignore[attr-defined]  # absent outside Windows
    kernel32 = windll("kernel32", use_last_error=True)
    psapi = windll("psapi", use_last_error=True)
    handle = kernel32.GetCurrentProcess()
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
    rss: int | None = None
    peak: int | None = None
    if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        rss = int(counters.WorkingSetSize)
        peak = int(counters.PeakWorkingSetSize)

    class FILETIME(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    created, exited, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
    cpu_user: float | None = None
    cpu_system: float | None = None
    if kernel32.GetProcessTimes(
        handle,
        ctypes.byref(created),
        ctypes.byref(exited),
        ctypes.byref(kernel),
        ctypes.byref(user),
    ):
        def seconds(item: FILETIME) -> float:
            ticks = int(item.high) << 32 | int(item.low)
            return round(ticks / 10_000_000, 3)  # 100 ns units

        cpu_user = seconds(user)
        cpu_system = seconds(kernel)

    threads: int | None = None
    open_files: int | None = None
    missing = {
        "threads": "no stdlib source for the thread count; not measured, not guessed",
        "open_files": "no stdlib source for the handle count; not measured, not guessed",
    }
    return {
        "available": True,
        "mechanism": "psapi + GetProcessTimes",
        "rss_bytes": rss,
        "peak_rss_bytes": peak,
        "cpu_user_seconds": cpu_user,
        "cpu_system_seconds": cpu_system,
        "threads": threads,
        "open_files": open_files,
        "missing": missing,
    }


def process_usage() -> dict[str, Any]:
    """What this process consumes, from the operating system, with the mechanism named."""
    system = platform.system()
    if system == "Windows":
        try:
            return _windows_usage()
        except (OSError, AttributeError) as exc:  # pragma: no cover - platform dependent
            return {
                "available": False,
                "mechanism": "psapi",
                "reason": f"{type(exc).__name__}: {exc}",
                "rss_bytes": None,
                "peak_rss_bytes": None,
                "cpu_user_seconds": None,
                "cpu_system_seconds": None,
                "threads": None,
                "open_files": None,
                "missing": {},
            }
    if system in ("Linux", "Darwin"):
        try:
            return _posix_usage()
        except (OSError, ImportError) as exc:  # pragma: no cover - platform dependent
            return {
                "available": False,
                "mechanism": "getrusage",
                "reason": f"{type(exc).__name__}: {exc}",
                "rss_bytes": None,
                "peak_rss_bytes": None,
                "cpu_user_seconds": None,
                "cpu_system_seconds": None,
                "threads": None,
                "open_files": None,
                "missing": {},
            }
    return {
        "available": False,
        "mechanism": "none",
        "reason": f"no measurement path for {system}",
        "rss_bytes": None,
        "peak_rss_bytes": None,
        "cpu_user_seconds": None,
        "cpu_system_seconds": None,
        "threads": None,
        "open_files": None,
        "missing": {},
    }


def disk_usage(
    paths: Sequence[pathlib.Path | str],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    exclude: Sequence[pathlib.Path | str] | None = None,
) -> dict[str, Any]:
    """Bytes and file counts below each path, bounded by a file cap and a wall-clock deadline.

    `exclude` is for the artefact that is being written while it measures: a support bundle that
    counts the half-written bundle next to it is not reproducible, and its own checksum proves it.
    """
    started = time.monotonic()
    skip = {pathlib.Path(item).expanduser().resolve() for item in (exclude or [])}
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    total_files = 0
    for raw in paths:
        path = pathlib.Path(raw).expanduser()
        entry: dict[str, Any] = {"path": str(path), "exists": path.exists(), "bytes": 0, "files": 0}
        if not entry["exists"] or not path.is_dir():
            entry["note"] = "not a directory" if entry["exists"] else "does not exist"
            entries.append(entry)
            continue
        bytes_here = 0
        files_here = 0
        truncated = False
        for current, _dirs, names in os.walk(path, followlinks=False):
            for name in names:
                full = os.path.join(current, name)
                if skip and pathlib.Path(current, name).resolve() in skip:
                    continue
                if files_here >= max_files or time.monotonic() - started > deadline_seconds:
                    truncated = True
                    break
                files_here += 1
                try:
                    bytes_here += os.stat(full, follow_symlinks=False).st_size
                except OSError:
                    # A file that vanished mid-walk or is not readable contributes nothing and is
                    # not counted as a zero-byte file.
                    files_here -= 1
                    entry["unreadable"] = entry.get("unreadable", 0) + 1
            if truncated:
                break
        entry.update({"bytes": bytes_here, "files": files_here, "truncated": truncated})
        if truncated:
            entry["limits"] = {"max_files": max_files, "deadline_seconds": deadline_seconds}
            entry["note"] = "at least the bytes shown: the walk stopped at its limits"
        total_bytes += bytes_here
        total_files += files_here
        entries.append(entry)
    return {
        "paths": entries,
        "total_bytes": total_bytes,
        "total_files": total_files,
        "seconds": round(time.monotonic() - started, 3),
        "limits": {"max_files": max_files, "deadline_seconds": deadline_seconds},
    }


def export_statistics(root: pathlib.Path | str | None) -> dict[str, Any]:
    """What the exports produced, from their manifests: counts, not prices."""
    if root is None:
        return {"root": None, "datasets": [], "rows_total": 0, "note": "no dataset root given"}
    path = pathlib.Path(root).expanduser()
    if not path.is_dir():
        return {"root": str(path), "datasets": [], "rows_total": 0, "note": "dataset root does not exist"}
    rows: list[dict[str, Any]] = []
    rows_total = 0
    for child in sorted(path.iterdir()):
        if not child.is_dir():
            continue
        manifest = child / "manifest.json"
        if not manifest.exists():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows.append({"name": child.name, "manifest": "unreadable"})
            continue
        counts = data.get("counts") or {}
        exported = counts.get("exported_rows")
        if isinstance(exported, int) and not isinstance(exported, bool):
            rows_total += exported
        quality_status = None
        quality = child / "quality_report.json"
        if quality.exists():
            try:
                quality_status = json.loads(quality.read_text(encoding="utf-8")).get("summary", {}).get("status")
            except (OSError, ValueError):
                quality_status = "unreadable"
        rows.append(
            {
                "name": child.name,
                "dataset_id": data.get("dataset_id"),
                "instrument": data.get("instrument"),
                "kind": (data.get("source") or {}).get("kind"),
                "rows": exported,
                "contracts": len(counts.get("contracts") or []) if isinstance(counts.get("contracts"), list) else None,
                "files": len(data.get("files") or []),
                "export_status": data.get("export_status"),
                "quality_status": quality_status,
            }
        )
    return {"root": str(path), "datasets": rows, "rows_total": rows_total}


def snapshot(
    root: pathlib.Path | str | None = None,
    *,
    state_root: pathlib.Path | str | None = None,
    dataset_root: pathlib.Path | str | None = None,
    include_process: bool = True,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
) -> dict[str, Any]:
    """One picture: the process, the disks, the exports. `include_process=False` for a bundle."""
    root = dataset_root if dataset_root is not None else root
    paths: list[pathlib.Path] = []
    if root is not None:
        paths.append(pathlib.Path(root).expanduser())
    if state_root is not None:
        paths.append(pathlib.Path(state_root).expanduser())
    result: dict[str, Any] = {
        "disk": disk_usage(paths, deadline_seconds=deadline_seconds),
        "exports": export_statistics(root),
    }
    if include_process:
        result["process"] = process_usage()
    return result


def _human_bytes(value: int | None) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def digest(
    root: pathlib.Path | str | None = None,
    *,
    state_root: pathlib.Path | str | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    exclude: Sequence[pathlib.Path | str] | None = None,
) -> dict[str, Any]:
    """The deterministic half of a snapshot: bytes, counts, export statistics — no clock, no process.

    A support bundle promises that two runs over the same installation are byte-identical. A
    measured RSS or a wall-clock duration in the same file would break that promise for a reason
    that has nothing to do with the user's problem.
    """
    exports = export_statistics(root)
    # Only the datasets and the state directory are measured — not every stray file next to them.
    # A support bundle dropped into the dataset root would otherwise count itself, and the walk
    # would report a different installation every time the user writes a bundle.
    paths: list[pathlib.Path] = []
    if root is not None:
        base = pathlib.Path(root).expanduser()
        paths.extend(base / entry["name"] for entry in exports.get("datasets") or [])
    if state_root is not None:
        paths.append(pathlib.Path(state_root).expanduser())
    picture = {"disk": disk_usage(paths, deadline_seconds=deadline_seconds, exclude=exclude), "exports": exports}
    disk = picture["disk"]
    keep = ("path", "exists", "bytes", "files", "truncated", "note")
    return {
        "disk": {
            "paths": [
                {name: entry.get(name) for name in keep if name in entry}
                for entry in disk.get("paths") or []
            ],
            "total_bytes": disk.get("total_bytes"),
            "total_files": disk.get("total_files"),
            "limits": disk.get("limits"),
        },
        "exports": picture["exports"],
    }


def render(picture: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    process = picture.get("process")
    if process is not None:
        if process.get("available"):
            lines.append(f"process  ({process.get('mechanism')})")
            lines.append(f"  resident now       {_human_bytes(process.get('rss_bytes'))}")
            lines.append(f"  resident peak      {_human_bytes(process.get('peak_rss_bytes'))}")
            user = process.get("cpu_user_seconds")
            system = process.get("cpu_system_seconds")
            lines.append(f"  cpu user / system  {user if user is not None else '—'} s / {system if system is not None else '—'} s")
            lines.append(f"  threads            {process.get('threads') if process.get('threads') is not None else '—'}")
            lines.append(f"  open files         {process.get('open_files') if process.get('open_files') is not None else '—'}")
            for name, reason in sorted((process.get("missing") or {}).items()):
                lines.append(f"  {name}: {reason}")
        else:
            lines.append(f"process  not measurable here: {process.get('reason')}")
    disk = picture.get("disk") or {}
    lines.append(f"disk  (walk bound: {disk.get('limits', {}).get('max_files')} files, "
                 f"{disk.get('limits', {}).get('deadline_seconds')} s; took {disk.get('seconds')} s)")
    for entry in disk.get("paths") or []:
        state = "truncated" if entry.get("truncated") else "complete"
        lines.append(
            f"  {entry['path']}: {_human_bytes(entry.get('bytes'))} in {entry.get('files')} file(s) [{state}]"
        )
        if entry.get("note"):
            lines.append(f"      {entry['note']}")
    exports = picture.get("exports") or {}
    lines.append(f"exports  ({exports.get('rows_total')} row(s) across {len(exports.get('datasets') or [])} dataset(s))")
    for entry in exports.get("datasets") or []:
        if entry.get("manifest") == "unreadable":
            lines.append(f"  {entry['name']}: manifest unreadable")
            continue
        lines.append(
            f"  {entry['name']}: {entry.get('rows') if entry.get('rows') is not None else '—'} row(s), "
            f"{entry.get('files')} file(s), {entry.get('kind') or 'kind not recorded'}, "
            f"quality {entry.get('quality_status') or 'not validated'}"
        )
    if exports.get("note"):
        lines.append(f"  {exports['note']}")
    return lines


__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "DEFAULT_MAX_FILES",
    "disk_usage",
    "export_statistics",
    "process_usage",
    "render",
    "snapshot",
]
