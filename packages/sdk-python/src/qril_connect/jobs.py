"""Agent job engine: a queue that survives the process that made it.

Five rules, each one paid for by a failure mode the product must not have:

1. **A job is a record on disk before any work starts.** `submit` writes the request, the state
   and the estimate; `run` is a separate act. A user can queue five exports, close the terminal
   and let the agent work — and a crash leaves a readable queue instead of a half-written dataset
   nobody can explain.
2. **"Is this job still running?" is answered by the kernel, not by a pid guess.** The worker
   holds an OS file lock on the job for its whole life; `kill -9` releases it, so `recover` can
   tell an orphaned job from a live one without heuristics about process names or heartbeats.
   A recovered job is marked `INTERRUPTED` and **not** rerun silently: someone asked for this
   dataset, and deciding to continue is theirs.
3. **Cancel is a request, checked between partitions.** A partition is written whole or not at
   all; interrupting mid-write would leave a file the manifest cannot describe. The export then
   leaves its manifest at `PARTIAL` — a cancelled job never looks finished.
4. **A job never reports `COMPLETE` unless the manifest does.** The manifest is the artefact; the
   job record is a pointer to it. If the two disagree the job becomes `PARTIAL` and says why.
5. **Disk space is checked as a lower bound, not as an estimate.** Free space must be at least the
   source's size before the first byte is written. The compressed output is smaller, but by how
   much is a property of the data, not something this tool can promise — so it warns below twice
   the source size instead of inventing a multiplier.

Layout of the state directory (default `~/.local/state/qril-connect/jobs`, `$QRCONNECT_JOBS`):

    jobs/<job_id>.json      one record per job, rewritten atomically
    jobs/<job_id>.lock      held by the worker for the job's lifetime
    jobs/<job_id>.cancel    present while a cancellation was requested
    agent.lock              one worker per state directory at a time
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO, Any

from .exporters.export import COMPLETE, IN_PROGRESS, PARTIAL, ExportRequest, export_rows
from .exporters.tick import export_ticks
from .model import Calendar, QcError, UsageError
from .source import header_of, iter_csv

QUEUED = "QUEUED"
RUNNING = "RUNNING"
JOB_COMPLETE = "COMPLETE"
JOB_PARTIAL = "PARTIAL"
CANCELLED = "CANCELLED"
FAILED = "FAILED"
INTERRUPTED = "INTERRUPTED"

FINAL_STATES = (JOB_COMPLETE, JOB_PARTIAL, CANCELLED, FAILED)
RESUMABLE_STATES = (INTERRUPTED, CANCELLED, JOB_PARTIAL, FAILED)

RECORD_SCHEMA_VERSION = "1.0.0"
PROGRESS_EVERY = 25
KINDS = ("bars", "ticks")
FORMATS = ("parquet", "csv")
STATE_ENV = "QRCONNECT_JOBS"


class JobError(QcError):
    """Anything the queue refuses to do, with the reason in the message."""


class JobNotFound(JobError):
    """No record with that id in this state directory."""


class JobRejected(JobError):
    """A request that is refused before any file is written."""


class JobCancelled(JobError):
    """Raised inside the partition hook to stop an export the user cancelled."""


def default_state_dir() -> pathlib.Path:
    """User state, never inside a dataset: a queue is not part of the data."""
    override = os.environ.get(STATE_ENV)
    if override:
        return pathlib.Path(override)
    state = os.environ.get("XDG_STATE_HOME")
    base = pathlib.Path(state) if state else pathlib.Path.home() / ".local" / "state"
    return base / "qril-connect" / "jobs"


def _now_us() -> int:
    return time.time_ns() // 1_000


def _write_atomic(path: pathlib.Path, payload: dict[str, Any]) -> None:
    """Write, fsync-free but rename-atomic: a reader sees the old or the new record, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class _FileLock:
    """An OS-level exclusive lock, released by the kernel when the process dies."""

    def __init__(self, path: pathlib.Path) -> None:
        self.path = path
        self._handle: IO[bytes] | None = None

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


@dataclass
class JobRequest:
    """The serialisable half of an export request. A job must outlive the process."""

    source: pathlib.Path
    out: pathlib.Path
    kind: str = "bars"
    tz: str | None = None
    timeframe: str = "1m"
    semantics: str = "close"
    formats: tuple[str, ...] = ("parquet",)
    calendar_file: pathlib.Path | None = None
    start: str | None = None
    end: str | None = None
    resume: bool = False
    dataset_id: str | None = None
    notes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "csv": str(self.source),
            "out": str(self.out),
            "kind": self.kind,
            "tz": self.tz,
            "timeframe": self.timeframe,
            "semantics": self.semantics,
            "formats": list(self.formats),
            "calendar": str(self.calendar_file) if self.calendar_file else None,
            "start": self.start,
            "end": self.end,
            "resume": self.resume,
            "dataset_id": self.dataset_id,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> JobRequest:
        return cls(
            source=pathlib.Path(payload["csv"]),
            out=pathlib.Path(payload["out"]),
            kind=payload.get("kind", "bars"),
            tz=payload.get("tz"),
            timeframe=payload.get("timeframe", "1m"),
            semantics=payload.get("semantics", "close"),
            formats=tuple(payload.get("formats") or ("parquet",)),
            calendar_file=pathlib.Path(payload["calendar"]) if payload.get("calendar") else None,
            start=payload.get("start"),
            end=payload.get("end"),
            resume=bool(payload.get("resume")),
            dataset_id=payload.get("dataset_id"),
            notes=dict(payload.get("notes") or {}),
        )


def _free_bytes(path: pathlib.Path) -> int:
    """Free space on the volume that would receive the output, resolved through parents."""
    probe = pathlib.Path(path).resolve()
    for candidate in (probe, *probe.parents):
        if candidate.exists():
            return shutil.disk_usage(candidate).free
    return shutil.disk_usage(pathlib.Path.cwd()).free


class JobStore:
    """A directory of job records, one worker at a time."""

    def __init__(self, root: pathlib.Path | None = None) -> None:
        self.root = pathlib.Path(root) if root is not None else default_state_dir()

    # -- records ---------------------------------------------------------------------------

    def _job_dir(self) -> pathlib.Path:
        return self.root / "jobs"

    def _record_path(self, job_id: str) -> pathlib.Path:
        return self._job_dir() / f"{job_id}.json"

    def _cancel_path(self, job_id: str) -> pathlib.Path:
        return self._job_dir() / f"{job_id}.cancel"

    def _lock_path(self, job_id: str) -> pathlib.Path:
        return self._job_dir() / f"{job_id}.lock"

    def _records(self) -> list[dict[str, Any]]:
        directory = self._job_dir()
        if not directory.exists():
            return []
        records: list[dict[str, Any]] = []
        for path in sorted(directory.glob("*.json")):
            try:
                records.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                # A corrupt queue is a finding, not something to skip: silently ignoring one
                # record would let a job disappear while its dataset stays half written.
                raise JobError(f"unreadable job record {path}: {exc}") from exc
        return records

    def jobs(self) -> list[dict[str, Any]]:
        """Every job, oldest first. Ordering is by creation, then id, so it is stable."""
        return sorted(self._records(), key=lambda job: (job["created_utc_us"], job["job_id"]))

    def get(self, job_id: str) -> dict[str, Any]:
        path = self._record_path(job_id)
        if not path.exists():
            raise JobNotFound(f"no job {job_id!r} in {self.root}")
        record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return record

    def _save(self, job: dict[str, Any]) -> dict[str, Any]:
        _write_atomic(self._record_path(job["job_id"]), job)
        return job

    def _note(self, job: dict[str, Any], state: str, note: str) -> dict[str, Any]:
        job["state"] = state
        job["history"].append({"at_utc_us": _now_us(), "state": state, "note": note})
        return job

    # -- submission ------------------------------------------------------------------------

    def submit(self, request: JobRequest, *, resume: bool = False) -> dict[str, Any]:
        """Validate and queue one job. Nothing is written outside the state directory."""
        request.resume = bool(request.resume or resume)
        self._validate(request)
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        now = _now_us()
        job: dict[str, Any] = {
            "job_id": job_id,
            "schema_version": RECORD_SCHEMA_VERSION,
            "created_utc_us": now,
            "state": QUEUED,
            "request": request.to_dict(),
            "progress": {"partitions": 0, "rows": 0},
            "attempts": 0,
            "pid": None,
            "started_utc_us": None,
            "finished_utc_us": None,
            "heartbeat_utc_us": None,
            "error": None,
            "result": None,
            "space": self._space_report(request),
            "history": [{"at_utc_us": now, "state": QUEUED, "note": "queued; no work has been done"}],
        }
        return self._save(job)

    def _space_report(self, request: JobRequest) -> dict[str, Any]:
        source_bytes = request.source.stat().st_size if request.source.exists() else 0
        free = _free_bytes(request.out)
        return {
            "source_bytes": source_bytes,
            "free_bytes_at_submit": free,
            "lower_bound_ok": free >= source_bytes,
            "comfortable": free >= 2 * source_bytes,
            "note": (
                "free space must be at least the source size; the output is smaller, by how much "
                "depends on the data and is not promised here"
            ),
        }

    def _validate(self, request: JobRequest) -> None:
        if request.kind not in KINDS:
            raise JobRejected(f"unknown job kind {request.kind!r}; expected one of {KINDS}")
        if not set(request.formats) <= set(FORMATS):
            raise JobRejected(f"unknown format(s) {sorted(set(request.formats) - set(FORMATS))}")
        if not request.source.exists() or not request.source.is_file():
            raise JobRejected(f"source does not exist: {request.source}")
        if request.source.stat().st_size == 0:
            raise JobRejected(f"source is empty: {request.source}")
        columns = set(header_of(request.source))
        # Ticks carry `utc_us`, bars carry `bar_utc_us`; a source with neither needs a zone,
        # and a zone is a decision the user makes, never a default this tool applies.
        stamp = "utc_us" if request.kind == "ticks" else "bar_utc_us"
        if stamp not in columns and not request.tz:
            raise JobRejected(
                f"the source has no {stamp} column and no --tz was given: refusing to guess "
                "which zone a local timestamp is in"
            )
        if not ({"time", "timestamp", stamp} & columns):
            raise JobRejected(
                f"source has no timestamp column: expected {stamp} or a local time column"
            )
        required = {"instrument", "contract", "price"} if request.kind == "ticks" else {
            "instrument",
            "contract",
            "open",
            "high",
            "low",
            "close",
            "volume",
        }
        missing = sorted(required - columns)
        if missing:
            raise JobRejected(f"source is missing required column(s): {', '.join(missing)}")

        out = request.out.resolve()
        manifest = out / "manifest.json"
        if manifest.exists():
            try:
                recorded = json.loads(manifest.read_text(encoding="utf-8"))
            except ValueError:
                recorded = {}
            if recorded.get("export_status") == COMPLETE and not request.resume:
                raise JobRejected(
                    f"{out} already holds a COMPLETE dataset ({recorded.get('dataset_id')}). "
                    "Pass resume to extend it, or choose another --out; a finished dataset is "
                    "not silently overwritten"
                )
        for job in self._records():
            if job["state"] in (QUEUED, RUNNING) and pathlib.Path(job["request"]["out"]).resolve() == out:
                raise JobRejected(
                    f"job {job['job_id']} ({job['state']}) is already writing {out}; "
                    "one dataset directory has one writer"
                )
        source_bytes = request.source.stat().st_size
        free = _free_bytes(out)
        if free < source_bytes:
            raise JobRejected(
                f"not enough space at {out}: {free:,} bytes free, the source alone is "
                f"{source_bytes:,} bytes. Free space before queuing, not after failing"
            )

    # -- lifecycle -------------------------------------------------------------------------

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel a queued job now, or ask a running one to stop after the current partition."""
        job = self.get(job_id)
        state = job["state"]
        if state == JOB_COMPLETE:
            raise JobRejected(f"job {job_id} is already complete; there is nothing to cancel")
        if state == CANCELLED:
            return job
        if state in (QUEUED, INTERRUPTED):
            self._note(job, CANCELLED, "cancelled before the worker touched it; no data was written")
            job["finished_utc_us"] = _now_us()
            return self._save(job)
        if state == RUNNING:
            self._cancel_path(job_id).write_text(str(_now_us()) + "\n", encoding="utf-8")
            self._note(job, state, "cancellation requested; the worker stops after the current partition")
            return self._save(job)
        raise JobRejected(f"job {job_id} is {state}; there is nothing to cancel")

    def resume(self, job_id: str) -> dict[str, Any]:
        """Re-queue an unfinished job, skipping the partitions whose checksums still match."""
        job = self.get(job_id)
        state = job["state"]
        if state not in RESUMABLE_STATES:
            raise JobRejected(
                f"job {job_id} is {state}; only {'/'.join(RESUMABLE_STATES)} jobs can be resumed"
            )
        job["request"]["resume"] = True
        job["error"] = None
        job["result"] = None
        job["finished_utc_us"] = None
        self._cancel_path(job_id).unlink(missing_ok=True)
        self._note(job, QUEUED, f"resumed from {state}; completed partitions are skipped while their checksum matches")
        return self._save(job)

    def recover(self) -> list[dict[str, Any]]:
        """Mark jobs whose worker died as `INTERRUPTED`. Never reruns them."""
        changed: list[dict[str, Any]] = []
        for job in self._records():
            if job["state"] != RUNNING:
                continue
            lock = _FileLock(self._lock_path(job["job_id"]))
            if not lock.try_acquire():
                continue  # a live worker owns it
            try:
                manifest_path = pathlib.Path(job["request"]["out"]) / "manifest.json"
                status = None
                if manifest_path.exists():
                    try:
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    except ValueError:
                        manifest = {}
                        status = "unreadable"
                    if manifest:
                        status = manifest.get("export_status")
                        # A killed worker never reaches its own exception handler, so the manifest
                        # still says IN_PROGRESS. Recovery is the moment that knows better, and a
                        # dataset nobody is writing must not keep advertising a run in progress.
                        if status in (IN_PROGRESS, None):
                            manifest["export_status"] = PARTIAL
                            manifest["interrupted_by"] = (
                                "worker process ended without finishing; recovered by "
                                "`qrconnect jobs recover`"
                            )
                            _write_atomic(manifest_path, manifest)
                            status = PARTIAL
                self._note(
                    job,
                    INTERRUPTED,
                    f"the worker that owned this job is gone; manifest is {status or 'absent'}. "
                    "Resume decides, this does not",
                )
                job["pid"] = None
                job["finished_utc_us"] = _now_us()
                job["error"] = "worker process ended without finishing"
                changed.append(self._save(job))
            finally:
                lock.release()
        return changed

    # -- execution -------------------------------------------------------------------------

    def run_next(self, *, on_partition: Callable[[str], None] | None = None) -> dict[str, Any] | None:
        """Run the oldest queued job. Returns the finished record, or None if the queue is empty.

        `on_partition` is called after each durable partition and may raise; that is how a test
        simulates the agent dying mid-export without pretending a flag is a crash.
        """
        self.recover()
        queued = [job for job in self._records() if job["state"] == QUEUED]
        if not queued:
            return None
        job = min(queued, key=lambda item: (item["created_utc_us"], item["job_id"]))

        agent_lock = _FileLock(self.root / "agent.lock")
        if not agent_lock.try_acquire():
            raise JobRejected(
                f"another agent process holds {self.root}; one worker per state directory, "
                "because two workers would write the same partitions"
            )
        try:
            job_lock = _FileLock(self._lock_path(job["job_id"]))
            if not job_lock.try_acquire():
                return None
            try:
                return self._execute(job, on_partition=on_partition)
            finally:
                job_lock.release()
        finally:
            agent_lock.release()

    def _execute(
        self, job: dict[str, Any], *, on_partition: Callable[[str], None] | None
    ) -> dict[str, Any]:
        request = JobRequest.from_dict(job["request"])
        job_id = job["job_id"]
        job["state"] = RUNNING
        job["pid"] = os.getpid()
        job["attempts"] = int(job["attempts"]) + 1
        job["started_utc_us"] = job.get("started_utc_us") or _now_us()
        job["heartbeat_utc_us"] = _now_us()
        job["error"] = None
        job["history"].append(
            {"at_utc_us": _now_us(), "state": RUNNING, "note": f"worker {os.getpid()} started attempt {job['attempts']}"}
        )
        self._save(job)

        calendar = self._calendar(request)
        seen: dict[str, float | int | None] = {"partitions": 0, "rows": 0, "partitions_total": None}

        def before_partition() -> None:
            """The gate that makes a cancel a cancel: no partition is written after the request."""
            if self._cancel_path(job_id).exists():
                raise JobCancelled("cancelled before the next partition; nothing after it was written")

        def progress(number: dict[str, Any]) -> None:
            """The export reports partitions and rows; this only stores them.

            The total is exact (the export knows it after reading the source), so a client can
            compute a percentage without inventing a denominator.
            """
            seen["partitions"] = number.get("partitions", seen["partitions"])
            seen["rows"] = number.get("rows", seen["rows"])
            total = number.get("partitions_total")
            if total is not None:
                seen["partitions_total"] = total
            # Measured, not projected: rows over the wall clock of THIS run. No ETA — a remaining
            # time would be a forecast, and this tool does not print forecasts.
            started = job.get("started_utc_us")
            elapsed_us = _now_us() - int(started) if started else 0
            rows = int(seen["rows"] or 0)
            if elapsed_us > 0 and rows > 0:
                seconds = elapsed_us / 1_000_000
                seen["elapsed_seconds"] = round(seconds, 2)
                seen["rows_per_second"] = round(rows / seconds, 1)
            job["progress"] = dict(seen)
            job["heartbeat_utc_us"] = _now_us()
            self._save(job)

        def hook(rel: str) -> None:
            if self._cancel_path(job_id).exists():
                # A request that arrived while this partition was being written stops here:
                # the partition is complete and describable, the next one does not start.
                raise JobCancelled(f"cancelled after partition {rel}; nothing after it was written")
            if on_partition is not None:
                on_partition(rel)

        try:
            if request.kind == "ticks":
                manifest = export_ticks(
                    iter_csv(request.source),
                    request.out,
                    source=request.source,
                    tz=request.tz,
                    calendar=calendar,
                    start=request.start,
                    end=request.end,
                    resume=request.resume,
                    on_partition=hook,
                    before_partition=before_partition,
                )
            else:
                manifest = export_rows(
                    iter_csv(request.source),
                    ExportRequest(
                        source=request.source,
                        out=request.out,
                        tz=request.tz,
                        timeframe=request.timeframe,
                        semantics=request.semantics,
                        formats=request.formats,
                        calendar=calendar,
                        start=request.start,
                        end=request.end,
                        resume=request.resume,
                        dataset_id=request.dataset_id,
                        notes=request.notes,
                    ),
                    on_partition=hook,
                    before_partition=before_partition,
                    on_progress=progress,
                )
        except JobCancelled as exc:
            self._cancel_path(job_id).unlink(missing_ok=True)
            self._note(job, CANCELLED, str(exc))
            job["finished_utc_us"] = _now_us()
            job["error"] = None
            job["progress"] = dict(seen)
            return self._save(job)
        except (UsageError, QcError) as exc:
            self._note(job, FAILED, f"{type(exc).__name__}: {exc}")
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["finished_utc_us"] = _now_us()
            job["progress"] = dict(seen)
            return self._save(job)
        except BaseException as exc:
            # Interrupt, SIGTERM, a bug: the record must say what happened before the process goes.
            self._note(job, INTERRUPTED, f"{type(exc).__name__}: {exc}")
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["finished_utc_us"] = _now_us()
            self._save(job)
            raise

        counts = manifest.get("counts", {})
        coverage = manifest.get("coverage", {})
        state = JOB_COMPLETE if manifest.get("export_status") == COMPLETE else JOB_PARTIAL
        note = (
            f"manifest says {manifest.get('export_status')}; "
            f"{counts.get('exported_rows')} rows in {counts.get('partitions')} partitions"
        )
        if state == JOB_PARTIAL:
            note += " — the job is PARTIAL because the dataset is; the two never disagree"
        self._note(job, state, note)
        job["finished_utc_us"] = _now_us()
        written = int(counts.get("partitions") or seen["partitions"] or 0)
        total = int(counts.get("partitions") or seen["partitions_total"] or 0)
        finished_rows = int(counts.get("exported_rows") or 0)
        spent_us = _now_us() - int(job.get("started_utc_us") or _now_us())
        job["progress"] = {
            "partitions": written,
            "partitions_total": total or None,
            "rows": finished_rows,
            # A throughput that was measured over this run, not estimated from a benchmark.
            "elapsed_seconds": round(spent_us / 1_000_000, 2) if spent_us > 0 else None,
            "rows_per_second": (
                round(finished_rows / (spent_us / 1_000_000), 1)
                if spent_us > 0 and finished_rows > 0
                else None
            ),
        }
        job["result"] = {
            "dataset_id": manifest.get("dataset_id"),
            "export_status": manifest.get("export_status"),
            "rows": counts.get("exported_rows"),
            "partitions": counts.get("partitions"),
            "partitions_written": counts.get("partitions_written"),
            "quality_status": coverage.get("status"),
            "manifest": str((request.out / "manifest.json").resolve()),
        }
        return self._save(job)

    def _calendar(self, request: JobRequest) -> Calendar | None:
        if request.calendar_file is None:
            return None
        payload = json.loads(request.calendar_file.read_text(encoding="utf-8"))
        return Calendar.from_dict(payload)


def describe(job: dict[str, Any]) -> dict[str, Any]:
    """A flat view for the CLI and the API: no history, no internals, stable keys."""
    result = job.get("result") or {}
    request = job.get("request") or {}
    return {
        "job_id": job["job_id"],
        "state": job["state"],
        "kind": request.get("kind"),
        "source": request.get("csv"),
        "out": request.get("out"),
        "created_utc_us": job["created_utc_us"],
        "finished_utc_us": job.get("finished_utc_us"),
        "attempts": job.get("attempts"),
        "partitions": (job.get("progress") or {}).get("partitions"),
        "partitions_total": (job.get("progress") or {}).get("partitions_total"),
        "rows": (job.get("progress") or {}).get("rows"),
        "rows_per_second": (job.get("progress") or {}).get("rows_per_second"),
        "dataset_id": result.get("dataset_id"),
        "quality_status": result.get("quality_status"),
        "error": job.get("error"),
    }


__all__ = [
    "CANCELLED",
    "FAILED",
    "FINAL_STATES",
    "INTERRUPTED",
    "JOB_COMPLETE",
    "JOB_PARTIAL",
    "QUEUED",
    "RESUMABLE_STATES",
    "RUNNING",
    "JobCancelled",
    "JobError",
    "JobNotFound",
    "JobRejected",
    "JobRequest",
    "JobStore",
    "default_state_dir",
    "describe",
]
