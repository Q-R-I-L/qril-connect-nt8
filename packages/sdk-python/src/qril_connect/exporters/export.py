"""Export pipeline: source rows in, partitioned dataset out.

Two rules shape this module, and both exist because the alternative is a dataset you
cannot audit:

1. **The manifest is written before the first data file.** If the process dies half way,
   what remains is a manifest that says `PARTIAL` next to the partitions it managed to
   write — never a directory of parquet files with no account of what is in them.
2. **The same input produces the same bytes.** Dataset and job identifiers are derived
   from the content (source checksum, instrument, contracts, period), not from a clock.
   Two runs of one source give bit-identical parquet, so the checksum in the manifest
   means something.

Layout is one partition per instrument, contract and local day:

    <out>/bars/<instrument>/<contract>/<YYYYMMDD>.parquet   (and .csv if requested)
    <out>/manifest.json
    <out>/checkpoint.json          (only while a run is resumable)
    <out>/quality_report.json

Memory: the source is read once into a `SortedBarSpool` (see `sorter.py`), which keeps a bounded
buffer and spills sorted runs to disk once the source is larger than that. Partitions are then
written as the merged stream crosses a day boundary, so at most one partition is in memory. A
source that fits in the buffer takes the path it always did — no run file is written and the
bytes are unchanged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from ..io_parquet import sha256_file, write_bars_csv, write_bars_parquet
from ..manifest import build_manifest, write_manifest
from ..model import (
    TOOL_VERSION,
    US_PER_SECOND,
    Bar,
    Calendar,
    QcError,
    UsageError,
    day_in_tz,
    utc_us,
)
from ..validators.quality import fold_partition, validate_dataset
from .sorter import DEFAULT_SPOOL_ROWS, SortedBarSpool, clean_stale_spools, spool_directory

COMPLETE = "COMPLETE"
PARTIAL = "PARTIAL"
IN_PROGRESS = "IN_PROGRESS"

MANIFEST_NAME = "manifest.json"
CHECKPOINT_NAME = "checkpoint.json"
CHECKPOINT_EVERY = 25
BARS_DIR = "bars"


class ManifestMissingError(QcError):
    """Raised when something tries to write data into a directory that has no manifest."""


@dataclass
class ExportRequest:
    """Everything that determines the output. Two identical requests give identical bytes."""

    source: pathlib.Path
    out: pathlib.Path
    tz: str | None = None
    timeframe: str = "1m"
    semantics: str = "close"
    formats: tuple[str, ...] = ("parquet",)
    calendar: Calendar | None = None
    start: str | None = None
    end: str | None = None
    resume: bool = False
    job_id: str | None = None
    dataset_id: str | None = None
    source_kind: str = "csv"
    nt8_version: str | None = None
    provider: str | None = None
    notes: dict[str, Any] = field(default_factory=dict)
    #: How many bars are held in memory before a sorted run is written. Not part of the output
    #: identity: a smaller buffer changes the number of run files, never the bytes.
    sort_buffer_rows: int = DEFAULT_SPOOL_ROWS


def _stable_id(*parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return digest[:12]


def parse_local_time(raw: str | None, tz: str | None) -> int:
    """Parse a local timestamp with an explicit IANA zone. Never assumes UTC."""
    if not raw:
        raise UsageError("row without bar_utc_us and without a time column")
    if tz is None:
        raise UsageError("--tz is required for sources that carry local timestamps")
    text = raw.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S", "%Y-%m-%d"):
        try:
            naive = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return utc_us(naive.replace(tzinfo=ZoneInfo(tz)))
    raise UsageError(f"unrecognised timestamp {raw!r} (expected e.g. 2026-09-17 09:30:00)")


def bar_from_row(row: dict[str, Any], request: ExportRequest, *, has_us: bool) -> Bar:
    """One source row as a canonical bar — the single place that decides how a row is read."""
    stamp = (
        int(row["bar_utc_us"])
        if has_us
        else parse_local_time(row.get("time") or row.get("timestamp"), request.tz)
    )
    return Bar(
        instrument=row["instrument"],
        contract=row["contract"],
        timeframe=row.get("timeframe") or request.timeframe,
        timestamp_semantics=row.get("timestamp_semantics") or request.semantics,
        bar_utc_us=stamp,
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=int(float(row["volume"])),
        is_partial=str(row.get("is_partial", "false")).lower() in ("1", "true", "yes"),
        session=row.get("session") or None,
        source=row.get("source") or request.source_kind,
    )


def iter_bars(rows: Iterable[dict[str, Any]], request: ExportRequest) -> Iterator[Bar]:
    """Turn source rows into canonical bars, one at a time.

    The first row decides whether the source carries UTC microseconds; a source without them
    needs `--tz`, and that is refused here instead of being guessed per row.
    """
    iterator = iter(rows)
    try:
        first = next(iterator)
    except StopIteration:
        raise UsageError(f"no rows in {request.source}") from None
    has_us = "bar_utc_us" in first
    if not has_us and not request.tz:
        raise UsageError("a source without bar_utc_us needs --tz (IANA zone of the local times)")
    yield bar_from_row(first, request, has_us=has_us)
    for row in iterator:
        yield bar_from_row(row, request, has_us=has_us)


def bars_from_rows(rows: Iterable[dict[str, Any]], request: ExportRequest) -> list[Bar]:
    """Every bar of a source as a list. Kept for callers that want the whole thing."""
    return list(iter_bars(rows, request))


def partition_path(instrument: str, contract: str, day: dt.date, suffix: str) -> str:
    """Relative path of one partition inside bars/. Stable, and safe on Windows."""
    safe_instrument = instrument.replace(" ", "_").replace("/", "_")
    safe_contract = contract.replace(" ", "_").replace("/", "_")
    return f"{safe_instrument}/{safe_contract}/{day:%Y%m%d}.{suffix}"


def require_manifest(dataset_dir: pathlib.Path) -> None:
    """Refuse to write data into a directory that has no manifest."""
    if not (dataset_dir / MANIFEST_NAME).exists():
        raise ManifestMissingError(
            f"refusing to write data into {dataset_dir}: no {MANIFEST_NAME}. "
            "A dataset without a manifest is not auditable, so this writer does not create one."
        )


def _fill_spool(
    rows: Iterable[dict[str, Any]], request: ExportRequest, spool: SortedBarSpool
) -> tuple[str, list[str], int, set[tuple[str, str, dt.date]]]:
    """Pass one: every bar into the spool, plus the identity the manifest needs.

    Only the *set* of instruments, contracts and partition keys is kept, never the rows. A source
    that mixes instruments is refused here, before a manifest exists, exactly as it was before.

    The partition keys are what makes an honest progress figure possible: after this pass the run
    knows how many partitions it will write, so "42 %" is a count and not an estimate.
    """
    instruments: set[str] = set()
    contracts: set[str] = set()
    partitions: set[tuple[str, str, dt.date]] = set()
    zone = request.tz or "UTC"
    count = 0
    for bar in iter_bars(rows, request):
        instruments.add(bar.instrument)
        contracts.add(bar.contract)
        partitions.add((bar.instrument, bar.contract, day_in_tz(bar.bar_utc_us, zone)))
        spool.add(bar)
        count += 1
    if len(instruments) > 1:
        raise UsageError(
            f"source mixes instruments {sorted(instruments)}: export one instrument per run, "
            "otherwise a partition's identity is ambiguous"
        )
    spool.seal()
    return next(iter(instruments)), sorted(contracts), count, partitions


def _read_checkpoint(dataset_dir: pathlib.Path) -> dict[str, Any]:
    path = dataset_dir / CHECKPOINT_NAME
    if not path.exists():
        return {"partitions": {}}
    checkpoint: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return checkpoint


def _write_checkpoint(dataset_dir: pathlib.Path, checkpoint: dict[str, Any]) -> None:
    path = dataset_dir / CHECKPOINT_NAME
    path.write_text(json.dumps(checkpoint, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def export_rows(
    rows: Iterable[dict[str, Any]],
    request: ExportRequest,
    *,
    on_partition: Callable[[str], None] | None = None,
    before_partition: Callable[[], None] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Write a partitioned dataset and its manifest. Returns the manifest.

    `rows` may be a generator: it is consumed once and spooled immediately, so the caller's
    iterator is never held open longer than the read.
    `on_partition` is called after each partition is durable; the callback may raise to
    simulate an interruption, and the manifest is then left saying `PARTIAL`.

    `before_partition` is called before each partition is written, which is the only point
    where a cancellation can take effect without leaving a file the manifest cannot describe.
    Checking after the write would stop the run one partition too late, and a cancel that
    still writes is not a cancel.

    `on_progress` receives `{"partitions", "partitions_total", "rows"}` — the total is the exact
    number of partitions this run will write, known once the source has been read, and it is sent
    once with `partitions: 0` before the first write so a client never has to guess.
    """
    request.out = pathlib.Path(request.out)
    request.out.mkdir(parents=True, exist_ok=True)
    source_hash = sha256_file(pathlib.Path(request.source))

    # A dataset of one day of 1-minute bars is small; a year is not. The spool makes the
    # difference invisible except for the temporary directory it uses while it works.
    removed = clean_stale_spools(request.out)
    run_dir = spool_directory(request.out)
    spool = SortedBarSpool(run_dir, max_rows=request.sort_buffer_rows)
    try:
        instrument, contracts, source_rows, planned = _fill_spool(rows, request, spool)

        dataset_id = request.dataset_id or (
            f"{instrument.lower()}-{_stable_id(instrument, *contracts, source_hash, request.timeframe, request.semantics)}"
        )
        job_id = request.job_id or f"job-{_stable_id(dataset_id, TOOL_VERSION)}"

        # A missing zone is only acceptable when the source carries UTC microseconds; that
        # check lives in iter_bars. Day partitioning then falls back to UTC, which is
        # recorded as partition_zone rather than being passed off as the source's zone.
        zone = request.tz or "UTC"

        manifest = build_manifest(
            export_job_id=job_id,
            dataset_id=dataset_id,
            source={
                "kind": request.source_kind,
                "path": str(request.source),
                "nt8_version": request.nt8_version,
                "provider": request.provider,
                "timezone": request.tz,
                "partition_zone": zone,
                "source_hash": source_hash,
                "source_files": 1,
            },
            timestamp_semantics=request.semantics,
            files=[],
            counts={
                "source_rows": source_rows,
                "exported_rows": 0,
                "rejected_rows": 0,
                "duplicate_rows": 0,
            },
            coverage={
                "status": "UNKNOWN",
                "cells_total": 0,
                "cells_pass": 0,
                "cells_fail": 0,
                "cells_unknown": 0,
                "calendar": request.calendar.name if request.calendar else None,
            },
            quality_report=None,
            requested_period=(
                {"start": request.start, "end": request.end}
                if request.start and request.end
                else None
            ),
        )
        manifest["export_status"] = IN_PROGRESS
        manifest["request"] = {
            "formats": list(request.formats),
            "timeframe": request.timeframe,
            "timezone": request.tz,
            "partition_zone": zone,
            "resume": request.resume,
            "notes": request.notes,
        }
        if on_progress is not None:
            on_progress({"partitions": 0, "partitions_total": len(planned), "rows": 0})
        if spool.spilled:
            # Only when it actually happened: a reader of a 2000-row manifest should not have to
            # wonder what an "external sort" is.
            manifest["request"]["external_sort"] = {
                "buffer_rows": request.sort_buffer_rows,
                "stale_spools_removed": removed,
            }
        if request.calendar is not None:
            (request.out / "calendar.json").write_text(
                json.dumps(request.calendar.to_dict(), indent=2) + "\n", encoding="utf-8"
            )
        # Manifest first: from here on, every file in this directory has an owner.
        write_manifest(request.out, manifest)
        require_manifest(request.out)

        checkpoint = _read_checkpoint(request.out) if request.resume else {"partitions": {}}
        done: dict[str, Any] = dict(checkpoint.get("partitions", {}))
        files: list[dict[str, Any]] = []
        # Rows once per partition, not once per written file: with two formats every row is
        # written twice, and `sum(f["rows"] for f in files)` then reports double the source.
        partition_rows: dict[tuple[str, str, str], int] = {}
        # The quality summaries are folded here, while each partition is in memory anyway: the
        # report then needs neither a second copy of the rows nor a read of the files it just wrote.
        report_tz = request.calendar.timezone if request.calendar else (request.tz or "UTC")
        scans: dict[tuple[str, str, str], Any] = {}

        current: tuple[str, str, dt.date] | None = None
        subset: list[Bar] = []

        def write_partition() -> None:
            """Write the partition held in `subset`, fold it into the report, then release it."""
            nonlocal subset, current
            if current is None or not subset:
                return
            part_instrument, part_contract, day = current
            partition_rows[(part_instrument, part_contract, day.isoformat())] = len(subset)
            if before_partition is not None:
                before_partition()
            for fmt in request.formats:
                suffix = "parquet" if fmt == "parquet" else "csv"
                rel = partition_path(part_instrument, part_contract, day, suffix)
                target = request.out / BARS_DIR / rel
                if (
                    request.resume
                    and rel in done
                    and target.exists()
                    and sha256_file(target) == done[rel].get("sha256")
                ):
                    facts = dict(done[rel], skipped=True)
                    files.append(facts)
                    continue
                if fmt == "parquet":
                    facts = write_bars_parquet(target, subset)
                else:
                    facts = write_bars_csv(target, subset)
                facts.update(
                    {
                        "path": rel,
                        "contract": part_contract,
                        "instrument": part_instrument,
                        "day": day.isoformat(),
                        "timeframe": request.timeframe,
                        "format": fmt,
                    }
                )
                files.append(facts)
                done[rel] = {
                    "path": rel,
                    "sha256": facts["sha256"],
                    "rows": facts["rows"],
                    "min_utc_us": facts.get("min_utc_us"),
                    "max_utc_us": facts.get("max_utc_us"),
                    "contract": part_contract,
                    "instrument": part_instrument,
                    "day": day.isoformat(),
                    "format": fmt,
                }
                checkpoint["partitions"] = done
                # Rewriting the whole checkpoint per partition is O(n^2) on a year of
                # 1-minute data; the crash window is bounded by this interval instead.
                if len(done) % CHECKPOINT_EVERY == 0:
                    _write_checkpoint(request.out, checkpoint)
                if on_partition is not None:
                    on_partition(rel)
            fold_partition(scans, [bar.as_row() for bar in subset], request.calendar, report_tz)
            subset = []
            if on_progress is not None:
                on_progress(
                    {
                        "partitions": len(partition_rows),
                        "partitions_total": len(planned),
                        "rows": sum(partition_rows.values()),
                    }
                )

        def counts_of_partitions() -> dict[str, int]:
            """Partitions, not files: two formats mean two files for one partition."""
            written = {
                (entry["instrument"], entry["contract"], entry["day"])
                for entry in files
                if not entry.get("skipped")
            }
            return {"partitions": len(partition_rows), "partitions_written": len(written)}

        try:
            # Pass two: the merged stream is ordered by (contract, bar_utc_us), so one day of one
            # contract cannot reappear after another has started — a partition is finished the
            # moment its day key changes.
            for bar in spool:
                bar.dataset_id = dataset_id
                bar.export_job_id = job_id
                key = (bar.instrument, bar.contract, day_in_tz(bar.bar_utc_us, zone))
                if key != current:
                    write_partition()
                    current = key
                subset.append(bar)
            write_partition()
        except BaseException as exc:
            # Includes KeyboardInterrupt: a run that stops early leaves a manifest that says so.
            manifest["export_status"] = PARTIAL
            manifest["files"] = files
            manifest["counts"]["exported_rows"] = sum(partition_rows.values())
            manifest["counts"].update(counts_of_partitions())
            manifest["interrupted_by"] = f"{type(exc).__name__}: {exc}"
            _write_checkpoint(request.out, checkpoint)
            write_manifest(request.out, manifest)
            raise

        _write_checkpoint(request.out, checkpoint)
        manifest["files"] = files
        manifest["counts"]["exported_rows"] = sum(partition_rows.values())
        manifest["counts"].update(counts_of_partitions())
        manifest["export_status"] = COMPLETE

        # The report is built from the summaries folded during the write, so the export never holds
        # two representations of the same rows and never parses its own output back.
        report = validate_dataset(
            request.out, calendar=request.calendar, tz=report_tz, scans=scans
        )
        # `scans` is released with the function: no `del`, which ruff reads as deleting a
        # name a nested function still uses.
        (request.out / "quality_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        manifest["coverage"] = {
            "status": report["summary"]["status"],
            "cells_total": report["summary"]["cells_total"],
            "cells_pass": report["summary"]["cells_pass"],
            "cells_fail": report["summary"]["cells_fail"],
            "cells_unknown": report["summary"]["cells_unknown"],
            "calendar": request.calendar.name if request.calendar else None,
        }
        manifest["quality_report"] = "quality_report.json"
        write_manifest(request.out, manifest)
        return manifest
    finally:
        spool.close()


def verify_dataset_checksums(dataset_dir: pathlib.Path) -> list[str]:
    """Recompute every checksum a manifest recorded, independently of the CLI."""
    dataset_dir = pathlib.Path(dataset_dir)
    path = dataset_dir / MANIFEST_NAME
    if not path.exists():
        return [f"no manifest at {path}"]
    manifest = json.loads(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for entry in manifest.get("files", []):
        target = dataset_dir / BARS_DIR / entry["path"]
        if not target.exists():
            problems.append(f"missing file: {entry['path']}")
            continue
        if sha256_file(target) != entry.get("sha256"):
            problems.append(f"checksum mismatch: {entry['path']}")
    return problems


def iso_utc(us: int) -> str:
    return dt.datetime.fromtimestamp(us / US_PER_SECOND, tz=dt.timezone.utc).isoformat()


__all__ = [
    "CHECKPOINT_NAME",
    "COMPLETE",
    "IN_PROGRESS",
    "PARTIAL",
    "ExportRequest",
    "ManifestMissingError",
    "bar_from_row",
    "bars_from_rows",
    "export_rows",
    "iso_utc",
    "iter_bars",
    "parse_local_time",
    "partition_path",
    "require_manifest",
    "verify_dataset_checksums",
]
