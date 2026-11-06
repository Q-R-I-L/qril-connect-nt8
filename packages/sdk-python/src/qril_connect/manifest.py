"""Manifest construction and verification.

A manifest is written for every export. It records what came in, what went out, what was
refused, and under which conventions — so an export stays auditable after the fact.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import uuid
from typing import Any

from .io_parquet import sha256_file
from .model import SCHEMA_VERSION, TOOL_NAME, TOOL_VERSION


def new_job_id() -> str:
    return f"job-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def new_dataset_id(instrument: str, contracts: list[str]) -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    joined = "-".join(sorted(contracts)) or "none"
    return f"{instrument.lower()}-{stamp}-{abs(hash(joined)) % 10_000:04d}"


def build_manifest(
    *,
    export_job_id: str,
    dataset_id: str,
    source: dict[str, Any],
    timestamp_semantics: str,
    files: list[dict[str, Any]],
    counts: dict[str, Any],
    coverage: dict[str, Any],
    quality_report: str | None = None,
    requested_period: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "export_job_id": export_job_id,
        "dataset_id": dataset_id,
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "commit": None},
        "source": source,
        "timestamp_semantics": timestamp_semantics,
        "files": files,
        "counts": counts,
        "coverage": coverage,
        "quality_report": quality_report,
        "requested_period": requested_period,
    }


def write_manifest(dataset_dir: pathlib.Path, manifest: dict[str, Any]) -> pathlib.Path:
    dataset_dir.mkdir(parents=True, exist_ok=True)
    path = dataset_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def verify_manifest(dataset_dir: pathlib.Path) -> list[str]:
    """Recompute every recorded checksum. Returns a list of problems (empty = clean)."""
    dataset_dir = pathlib.Path(dataset_dir)
    path = dataset_dir / "manifest.json"
    if not path.exists():
        return [f"no manifest at {path}"]
    manifest = json.loads(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for entry in manifest.get("files", []):
        target = dataset_dir / "bars" / entry["path"]
        if not target.exists():
            problems.append(f"missing file: {entry['path']}")
            continue
        digest = sha256_file(target)
        if digest != entry.get("sha256"):
            problems.append(
                f"checksum mismatch: {entry['path']} (manifest {entry.get('sha256', '?')[:12]}…, file {digest[:12]}…)"
            )
    return problems
