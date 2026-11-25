"""The job queue: it must survive the process, and it must never look finished when it is not.

Every test here is a failure mode that costs someone a dataset: a job that vanishes with the
process, an orphaned job that reruns itself, a cancel that leaves a half-written partition, a
crash that reports success, a dataset overwritten because the queue forgot it was writing it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest

from qril_connect.exporters.export import COMPLETE, IN_PROGRESS, MANIFEST_NAME, PARTIAL
from qril_connect.jobs import (
    CANCELLED,
    INTERRUPTED,
    JOB_COMPLETE,
    QUEUED,
    RUNNING,
    JobError,
    JobNotFound,
    JobRejected,
    JobRequest,
    JobStore,
    describe,
)

TZ = "America/New_York"
SRC = pathlib.Path(__file__).resolve().parents[1] / "src"


def _source(tmp_path: pathlib.Path, *, days: int = 3, minutes: int = 10) -> pathlib.Path:
    from conftest import session_rows, write_source

    rows = []
    for offset in range(days):
        rows.extend(
            session_rows(dt.date(2026, 9, 14) + dt.timedelta(days=offset), "MNQ 12-26", minutes=minutes)
        )
    return write_source(tmp_path / "source.csv", rows)


def _store(tmp_path: pathlib.Path) -> JobStore:
    return JobStore(tmp_path / "state")


def _request(tmp_path: pathlib.Path, *, days: int = 3, out: str = "dataset") -> JobRequest:
    return JobRequest(source=_source(tmp_path, days=days), out=tmp_path / out, tz=TZ)


def _manifest(out: pathlib.Path) -> dict:
    return json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))


def test_submit_writes_a_queued_record_and_creates_no_data(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))

    assert job["state"] == QUEUED
    assert (store.root / "jobs" / f"{job['job_id']}.json").exists()
    assert not (tmp_path / "dataset").exists()
    assert job["space"]["lower_bound_ok"] is True
    assert [entry["state"] for entry in job["history"]] == [QUEUED]
    assert store.get(job["job_id"])["job_id"] == job["job_id"]


def test_run_next_completes_and_the_job_agrees_with_the_manifest(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))

    finished = store.run_next()
    assert finished is not None
    assert finished["job_id"] == job["job_id"]
    assert finished["state"] == JOB_COMPLETE
    assert finished["attempts"] == 1
    assert finished["result"]["export_status"] == COMPLETE
    assert finished["result"]["dataset_id"] == _manifest(tmp_path / "dataset")["dataset_id"]
    assert finished["result"]["rows"] == _manifest(tmp_path / "dataset")["counts"]["exported_rows"]
    assert [entry["state"] for entry in finished["history"]] == [QUEUED, RUNNING, JOB_COMPLETE]
    assert finished["finished_utc_us"] >= finished["started_utc_us"]


def test_progress_has_a_denominator_while_the_job_is_still_writing(tmp_path):
    """The queue must be able to show "2 of 3", not "2" — the total is exact, so it is stated."""
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))
    sampled: dict = {}

    def look(rel: str) -> None:
        if rel.endswith("20260915.parquet"):
            sampled.update(describe(_store(tmp_path).get(job["job_id"])))

    finished = store.run_next(on_partition=look)
    assert finished is not None
    # `on_partition` fires per written file, the progress figure after the partition is folded —
    # so the moment the second file is durable, exactly one partition is complete.
    assert sampled["partitions"] == 1
    assert sampled["partitions_total"] == 3
    assert sampled["rows"] and int(sampled["rows"]) > 0

    manifest = _manifest(tmp_path / "dataset")
    assert finished["progress"]["partitions"] == manifest["counts"]["partitions"]
    assert finished["progress"]["partitions_total"] == manifest["counts"]["partitions"]
    assert finished["progress"]["rows"] == manifest["counts"]["exported_rows"]
    # A measured throughput, and nothing that looks like a forecast.
    assert finished["progress"]["elapsed_seconds"] > 0
    assert finished["progress"]["rows_per_second"] > 0
    assert "eta_seconds" not in finished["progress"]


def test_an_empty_queue_returns_none_instead_of_an_error(tmp_path):
    assert _store(tmp_path).run_next() is None


def test_cancelling_a_queued_job_stops_it_before_any_work(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))

    cancelled = store.cancel(job["job_id"])
    assert cancelled["state"] == CANCELLED
    assert "no data was written" in cancelled["history"][-1]["note"]
    assert store.run_next() is None
    assert not (tmp_path / "dataset").exists()


def test_cancelling_a_running_job_leaves_a_partial_manifest(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))

    def stop_after_second(rel: str) -> None:
        if rel.endswith("20260915.parquet"):
            store.cancel(job["job_id"])

    finished = store.run_next(on_partition=stop_after_second)
    assert finished is not None
    assert finished["state"] == CANCELLED
    manifest = _manifest(tmp_path / "dataset")
    assert manifest["export_status"] == PARTIAL
    # Nothing was written after the cancel point, and the manifest names what exists.
    written = sorted(entry["path"] for entry in manifest["files"])
    assert written == ["MNQ/MNQ_12-26/20260914.parquet", "MNQ/MNQ_12-26/20260915.parquet"]


def test_resume_after_a_cancel_skips_the_partitions_already_on_disk(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))

    def stop_after_second(rel: str) -> None:
        if rel.endswith("20260915.parquet"):
            store.cancel(job["job_id"])

    store.run_next(on_partition=stop_after_second)
    store.resume(job["job_id"])
    finished = store.run_next()

    assert finished is not None
    assert finished["state"] == JOB_COMPLETE
    assert finished["attempts"] == 2
    manifest = _manifest(tmp_path / "dataset")
    assert manifest["export_status"] == COMPLETE
    assert manifest["counts"]["partitions"] == 3
    assert manifest["counts"]["partitions_written"] == 1
    assert len([entry for entry in manifest["files"] if entry.get("skipped")]) == 2


def test_a_killed_worker_is_interrupted_not_complete_and_resume_finishes_it(tmp_path):
    """`kill -9` mid-export: the job must say so, the manifest must say PARTIAL, resume must finish.

    Thirty daily partitions, killed after the 27th: the checkpoint holds 25, so resume proves
    both halves of the claim — the crash window is real, and it is bounded.
    """
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path, days=30))
    script = tmp_path / "worker.py"
    script.write_text(
        "import os, signal, sys\n"
        "from qril_connect.jobs import JobStore\n"
        "store = JobStore(sys.argv[1])\n"
        "seen = 0\n"
        "def hook(rel):\n"
        "    global seen\n"
        "    seen += 1\n"
        "    if seen == 27:\n"
        "        os.kill(os.getpid(), signal.SIGKILL)\n"
        "store.run_next(on_partition=hook)\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONPATH=str(SRC))
    killed = subprocess.run(
        [sys.executable, str(script), str(store.root)],
        check=False,
        env=env,
        capture_output=True,
        timeout=120,
    )
    assert killed.returncode == -signal.SIGKILL

    # A killed process cannot write anything, so the manifest still says IN_PROGRESS. The one
    # claim it must never make is COMPLETE, and that is what is asserted before recovery runs.
    assert store.get(job["job_id"])["state"] == RUNNING
    assert _manifest(tmp_path / "dataset")["export_status"] == IN_PROGRESS

    recovered = store.recover()
    assert [entry["job_id"] for entry in recovered] == [job["job_id"]]
    assert recovered[0]["state"] == INTERRUPTED
    assert "PARTIAL" in recovered[0]["history"][-1]["note"]
    # Recovery is the moment that knows the worker is gone; it repairs the status it can prove.
    assert _manifest(tmp_path / "dataset")["export_status"] == PARTIAL
    assert "recovered" in _manifest(tmp_path / "dataset")["interrupted_by"]

    store.resume(job["job_id"])
    finished = store.run_next()
    assert finished is not None
    assert finished["state"] == JOB_COMPLETE
    manifest = _manifest(tmp_path / "dataset")
    assert manifest["export_status"] == COMPLETE
    assert manifest["counts"]["partitions"] == 30
    # 25 were recorded in the checkpoint before the kill; the two after it are rewritten.
    assert manifest["counts"]["partitions_written"] == 5


def test_recover_leaves_a_live_worker_alone(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path, days=1))
    script = tmp_path / "slow_worker.py"
    script.write_text(
        "import sys, time\n"
        "from qril_connect.jobs import JobStore\n"
        "store = JobStore(sys.argv[1])\n"
        "def hook(rel):\n"
        "    time.sleep(3.0)\n"
        "store.run_next(on_partition=hook)\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONPATH=str(SRC))
    worker = subprocess.Popen([sys.executable, str(script), str(store.root)], env=env)

    try:
        deadline = time.time() + 20
        while time.time() < deadline and store.get(job["job_id"])["state"] != RUNNING:
            time.sleep(0.05)
        assert store.get(job["job_id"])["state"] == RUNNING

        assert store.recover() == []  # the lock is held, so the job is alive
        assert store.get(job["job_id"])["state"] == RUNNING
    finally:
        worker.wait(timeout=60)

    assert store.get(job["job_id"])["state"] == JOB_COMPLETE
    assert store.recover() == []  # finished is not orphaned


def test_a_complete_job_cannot_be_resumed(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))
    store.run_next()
    with pytest.raises(JobRejected):
        store.resume(job["job_id"])


def test_submit_refuses_a_missing_source(tmp_path):
    store = _store(tmp_path)
    request = JobRequest(source=tmp_path / "nope.csv", out=tmp_path / "out", tz=TZ)
    with pytest.raises(JobRejected, match="does not exist"):
        store.submit(request)
    assert store.jobs() == []


def test_submit_refuses_local_timestamps_without_a_zone(tmp_path):
    import csv

    source = tmp_path / "local.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["instrument", "contract", "time", "open", "high", "low", "close", "volume"])
        writer.writerow(["MNQ", "MNQ 12-26", "2026-09-14 09:31:00", 1, 2, 0.5, 1.5, 10])

    store = _store(tmp_path)
    with pytest.raises(JobRejected, match="bar_utc_us"):
        store.submit(JobRequest(source=source, out=tmp_path / "out"))


def test_submit_refuses_a_source_without_the_columns_the_writer_needs(tmp_path):
    import csv

    source = tmp_path / "thin.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["instrument", "contract", "bar_utc_us", "close"])
        writer.writerow(["MNQ", "MNQ 12-26", 1_789_000_000_000_000, 21_000.0])

    with pytest.raises(JobRejected, match="required column"):
        _store(tmp_path).submit(JobRequest(source=source, out=tmp_path / "out", tz=TZ))


def test_submit_refuses_insufficient_space(tmp_path, monkeypatch):
    request = _request(tmp_path)

    class Usage:
        total = 10
        used = 9
        free = 1  # one byte: below the source size

    monkeypatch.setattr("qril_connect.jobs.shutil.disk_usage", lambda _path: Usage)
    with pytest.raises(JobRejected, match="not enough space"):
        _store(tmp_path).submit(request)


def test_two_jobs_cannot_write_the_same_dataset(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))
    with pytest.raises(JobRejected, match=job["job_id"]):
        store.submit(_request(tmp_path))


def test_a_complete_dataset_is_not_silently_overwritten(tmp_path):
    store = _store(tmp_path)
    store.submit(_request(tmp_path))
    store.run_next()

    with pytest.raises(JobRejected, match="COMPLETE"):
        store.submit(_request(tmp_path))
    # Extending it is a decision the user states.
    assert store.submit(_request(tmp_path), resume=True)["state"] == QUEUED


def test_unknown_job_ids_are_an_error_not_an_empty_record(tmp_path):
    with pytest.raises(JobNotFound):
        _store(tmp_path).get("job-doesnotexist")


def test_a_temporary_record_is_not_part_of_the_queue(tmp_path):
    store = _store(tmp_path)
    store.submit(_request(tmp_path))
    job_dir = store.root / "jobs"
    (job_dir / "job-halfwritten.json.tmp").write_text('{"broken": ', encoding="utf-8")

    assert len(store.jobs()) == 1
    # A genuinely corrupt record is a finding: it must stop the queue, not disappear from it.
    (job_dir / "job-broken.json").write_text('{"broken": ', encoding="utf-8")
    with pytest.raises(JobError, match="unreadable job record"):
        store.jobs()


def test_job_ids_are_unique_and_the_queue_is_ordered(tmp_path):
    store = _store(tmp_path)
    first = store.submit(_request(tmp_path, out="a"))
    second = store.submit(_request(tmp_path, out="b"))

    assert first["job_id"] != second["job_id"]
    assert [job["job_id"] for job in store.jobs()] == [first["job_id"], second["job_id"]]
    assert {job["state"] for job in store.jobs()} == {QUEUED}


def test_a_queued_tick_job_runs_and_writes_ticks(tmp_path):
    import csv

    source = tmp_path / "ticks.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["instrument", "contract", "utc_us", "price", "volume", "price_type"])
        for index in range(5):
            writer.writerow(["MNQ", "MNQ 12-26", 1_789_000_000_000_000 + index, 21_000.25, 1, "last"])

    store = _store(tmp_path)
    job = store.submit(JobRequest(source=source, out=tmp_path / "ticks", kind="ticks"))
    finished = store.run_next()

    assert finished is not None
    assert finished["job_id"] == job["job_id"]
    assert finished["state"] == JOB_COMPLETE
    assert list((tmp_path / "ticks" / "ticks").rglob("*.parquet"))
    assert describe(finished)["quality_status"] is not None


def test_describe_is_a_stable_view_without_internals(tmp_path):
    store = _store(tmp_path)
    job = store.submit(_request(tmp_path))
    view = describe(job)

    assert set(view) == {
        "job_id",
        "state",
        "kind",
        "source",
        "out",
        "created_utc_us",
        "finished_utc_us",
        "attempts",
        "partitions",
        "partitions_total",
        "rows",
        "rows_per_second",
        "dataset_id",
        "quality_status",
        "error",
    }
    assert view["state"] == QUEUED
    assert view["kind"] == "bars"
