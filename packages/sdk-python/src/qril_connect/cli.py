"""Command line interface.

Exit codes are part of the contract, because CI and scripts depend on them:
  0  clean (PASS, or a completed export)
  1  usage / configuration error
  2  FAIL  — at least one finding the data cannot survive
  3  UNKNOWN — nothing failed, but completeness could not be judged
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys
import tempfile
import time
from collections.abc import Iterator
from typing import Any

from . import __version__
from . import config as config_module
from . import policy as policy_module
from . import resources as resources_module
from .api import address_of, print_auth, serve_in_background
from .calendars import render as render_calendar
from .calendars import summarise as summarise_calendar
from .connection import inspect as inspect_addon
from .connection import render as render_connection
from .continuous import ROLL_RULES, build_continuous, roll_plan
from .contractsgen import check_outputs, find_schema_dir, load_schemas, write_outputs
from .demo import build_demo
from .depth import measure as measure_depth
from .depth import render as render_depth
from .diagnostics import build_bundle, doctor_lines
from .executions import read_executions_csv, write_executions
from .exporters.export import MANIFEST_NAME, ExportRequest, export_rows
from .exporters.tick import export_ticks, validate_ticks
from .history import PRICE_FIELDS, HistoryError, HistoryRequest, open_pipe, pull
from .history import render_summary as render_history_summary
from .integrations.qril import adopt as qril_adopt
from .integrations.qril import prepare as qril_prepare
from .integrations.qril import read_token_file, render_prepare
from .integrations.qril import render_status as render_pairing
from .integrations.qril import revoke as qril_revoke
from .integrations.qril import status as qril_status
from .jobs import (
    JOB_COMPLETE,
    JobError,
    JobRequest,
    JobStore,
    describe,
)
from .logs import EventLog, open_log
from .logs import parse_level as parse_log_level
from .logs import read_events as read_log
from .logs import render as render_log
from .manifest import verify_manifest
from .mcp import serve_stdio
from .model import FAIL, PASS, SCHEMA_VERSION, UNKNOWN, Calendar, UsageError
from .quotes import DEFAULT_MAX_AGE_SECONDS, QuoteRequest
from .quotes import assess as assess_quote
from .quotes import render as render_quote
from .quotes import snapshot as read_snapshot
from .reconcile import reconcile
from .reconcile import render as render_reconcile
from .releasebundle import build as build_release_bundle
from .releasebundle import render as render_release_bundle
from .rollover import render as render_rollover
from .rollover import report as rollover_report
from .snapshots import read_accounts_csv, read_positions_csv, write_accounts, write_positions
from .source import iter_csv
from .validators.quality import render_text, validate_dataset
from .validators.report import render_html
from .verify import compare, load_reference_csv
from .website import build as build_site
from .website import render as render_site

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_FAIL = 2
EXIT_UNKNOWN = 3

#: Where a pipe pull keeps the rows it received, inside the dataset. The raw source is
#: kept on purpose: `verify`, `depth` and a later re-export can all be run against it,
#: and a dataset whose source is gone cannot be reproduced.
SOURCE_DIR = "source"


def _repo_root_for(schema_dir: pathlib.Path) -> pathlib.Path:
    """The checkout a schema directory belongs to.

    `<repo>/packages/data-contracts/schema` is the layout, so the root is three parents up. This
    exists because `qrconnect types --check` otherwise resolves `packages/...` against the current
    directory — run it from `packages/sdk-python` and it reports both bindings missing while they
    sit right there. If the schema directory does not look like the repository layout (someone
    passed `--schemas` pointing elsewhere), fall back to the current directory as before.
    """
    parents = schema_dir.resolve().parents
    if len(parents) > 2:
        repo = parents[2]
        if (repo / "packages/sdk-python/src/qril_connect").is_dir():
            return repo
    return pathlib.Path(".")


def _log(*, roots: list[pathlib.Path] | None = None) -> EventLog:
    """Best effort: a log line that cannot be written must never fail the command."""
    try:
        return open_log(roots=roots)
    except Exception:
        return EventLog(level="error")


def _status_exit(status: str) -> int:
    return {PASS: EXIT_OK, FAIL: EXIT_FAIL, UNKNOWN: EXIT_UNKNOWN}.get(status, EXIT_UNKNOWN)


def cmd_version(_: argparse.Namespace) -> int:
    print(f"qril-connect {__version__} (schema {SCHEMA_VERSION})")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    """Print what this installation can and cannot do. Evidence, not marketing."""
    root = pathlib.Path(args.root) if args.root else None
    lines = doctor_lines(root)
    for line in lines:
        print(line)
    healthy = "MISSING" not in "\n".join(lines)
    return EXIT_OK if healthy else EXIT_USAGE


def cmd_support_bundle(args: argparse.Namespace) -> int:
    """A redacted ZIP to attach to a bug report: metadata, no data, no credentials."""
    summary = build_bundle(
        pathlib.Path(args.out),
        dataset_root=pathlib.Path(args.root) if args.root else None,
        state_dir=pathlib.Path(args.state) if getattr(args, "state", None) else None,
        token_file=pathlib.Path(args.token_file) if args.token_file else None,
    )
    print(f"bundle    {summary['path']}  ({summary['bytes']:,} bytes)")
    print(f"members   {', '.join(summary['members'])}")
    print(f"content   {summary['datasets']} dataset(s), {summary['jobs']} job(s) — metadata only")
    counts = summary["redactions"]
    print(
        "redacted  "
        f"{counts['token']} token occurrence(s), {counts['home']} home path(s), "
        f"{counts['root']} root path(s), {counts['profile']} Windows profile(s)"
    )
    if not summary["secrets_present"]:
        print("          no API token found on this machine; nothing to redact in that class")
    return EXIT_OK


def cmd_demo(args: argparse.Namespace) -> int:
    paths = build_demo(pathlib.Path(args.out))
    print(f"demo datasets written to {pathlib.Path(args.out).resolve()}")
    for name, path in paths.items():
        print(f"  {name:<14} {path}")
    print("\nnext:")
    print(f"  qrconnect validate {paths['with_calendar']}")
    print(f"  qrconnect validate {paths['no_calendar']}")
    return EXIT_OK


def _is_tick_dataset(dataset: pathlib.Path) -> bool:
    return (dataset / "ticks").is_dir() and not (dataset / "bars").is_dir()


def cmd_validate(args: argparse.Namespace) -> int:
    dataset = pathlib.Path(args.dataset)
    calendar = None
    if args.calendar:
        calendar = Calendar.from_dict(json.loads(pathlib.Path(args.calendar).read_text(encoding="utf-8")))
    if _is_tick_dataset(dataset):
        report = validate_ticks(dataset, calendar=calendar, tz=args.tz)
    else:
        report = validate_dataset(dataset, calendar=calendar, tz=args.tz)

    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    else:
        (dataset / "quality_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
    if args.html:
        pathlib.Path(args.html).write_text(render_html(report), encoding="utf-8")
    if not args.quiet:
        print(render_text(report))
    if args.json and not args.quiet:
        print(f"\nreport: {args.json}")
    return _status_exit(report["summary"]["status"])


def cmd_depth(args: argparse.Namespace) -> int:
    """Measure what the source holds before an export is started. Never estimates."""
    source = pathlib.Path(args.csv)
    if not source.exists():
        raise UsageError(f"source does not exist: {source}")
    depth = measure_depth(iter_csv(source), tz=args.tz, start=args.start, end=args.end)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(depth, indent=2) + "\n", encoding="utf-8")
    print(render_depth(depth, source=source))
    if args.json:
        print(f"\nreport: {args.json}")
    return EXIT_OK


def _template_dir() -> pathlib.Path:
    return pathlib.Path(__file__).with_name("templates") / "calendars"


def cmd_history(args: argparse.Namespace) -> int:
    """Pull history from the add-on over the pipe, and export it in one step."""
    import datetime as dt
    from .calendars import default_template_for, trade_day_window
    from .model import Calendar

    window_start_us = window_end_us = None
    if args.kind != "tick":
        calendar_name = getattr(args, "calendar", None) or default_template_for(args.instrument)
        if calendar_name:
            path = pathlib.Path(calendar_name)
            if not path.exists():
                name = calendar_name if calendar_name.endswith(".json") else f"{calendar_name}.json"
                path = _template_dir() / name
            if not path.exists():
                raise UsageError(f"calendar does not exist: {calendar_name}")
            calendar = Calendar.from_dict(json.loads(path.read_text(encoding="utf-8")))
            window = trade_day_window(
                calendar, dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
            )
            if window is None:
                raise UsageError(
                    f"calendar {calendar_name} has no session between {args.start} and {args.end}"
                )
            window_start_us, window_end_us = window

    request = HistoryRequest(
        instrument=args.instrument,
        contract=args.contract,
        start=args.start,
        end=args.end,
        kind=args.kind,
        timeframe=args.timeframe,
        tz=args.tz,
        max_rows_per_block=args.max_rows,
        window_start_us=window_start_us,
        window_end_us=window_end_us,
    )
    out = pathlib.Path(args.out) if args.out else None
    staging: pathlib.Path | None = None
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        staging = out / SOURCE_DIR / _source_name(request)
        staging.parent.mkdir(parents=True, exist_ok=True)

    try:
        channel = open_pipe(args.pipe, timeout=args.timeout)
        stream = pull(channel, request)
    except HistoryError as exc:
        raise UsageError(str(exc)) from None
    columns = ["bar_utc_us", "instrument", "contract", *PRICE_FIELDS, "volume", "is_partial", "source"]
    written = 0
    try:
        handle = staging.open("w", encoding="utf-8", newline="") if staging else None
        try:
            writer = csv.DictWriter(handle, fieldnames=columns) if handle else None
            if writer:
                writer.writeheader()
            for row in stream:
                written += 1
                if writer:
                    writer.writerow({name: row.get(name, "") for name in columns})
        finally:
            if handle:
                handle.close()
    except HistoryError as exc:
        raise UsageError(str(exc)) from None
    finally:
        stream.close()

    summary = stream.summary.as_dict()
    summary["rows_written"] = written
    print(render_history_summary(summary, request))
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if out is None:
        # A measurement run: nothing was exported, and the exit code says whether the
        # stream was complete. `UNKNOWN` when the add-on said it delivered less than asked.
        return EXIT_UNKNOWN if summary["truncated"] else EXIT_OK

    assert staging is not None  # set above whenever `out` is set
    manifest = export_rows(
        iter_csv(staging),
        ExportRequest(
            source=staging,
            out=out,
            tz=args.tz,
            timeframe=args.timeframe,
            formats=tuple(args.formats.split(",")),
            source_kind="pipe",
            nt8_version=(summary["hello"] or {}).get("nt_version"),
            job_id=args.job_id,
            dataset_id=args.dataset_id,
            notes={"history": summary},
        ),
    )
    print()
    print(f"dataset   {manifest['dataset_id']}")
    print(f"rows      {manifest['counts']['exported_rows']}")
    print(f"manifest  {out / MANIFEST_NAME}")
    return EXIT_UNKNOWN if summary["truncated"] else EXIT_OK


def _source_name(request: HistoryRequest) -> str:
    safe_instrument = request.instrument.replace(" ", "_").replace("/", "_")
    safe_contract = request.contract.replace(" ", "_").replace("/", "_")
    return f"{safe_instrument}_{safe_contract}_{request.start}_{request.end}.csv"


def cmd_addon(args: argparse.Namespace) -> int:
    """What is on the other end of the pipe, and what it can do (OB-01).

    Three outcomes with three exit codes, because they are different problems: not
    connected (1) is an installation question, incompatible (2) is a version question,
    and unconfirmed (3) is an add-on that predates the capability list.
    """
    required = tuple(name.strip() for name in (args.require or "").split(",") if name.strip())
    report = inspect_addon(args.pipe, required=required, timeout=args.timeout)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(report.as_dict(), indent=2) + "\n", encoding="utf-8")
    print(render_connection(report))
    return report.exit_code


def cmd_quotes(args: argparse.Namespace) -> int:
    """Read one price snapshot from the add-on and judge whether it is still usable.

    No export and no dataset: a snapshot is a moment, not history. The verdict is the
    product here — `STALE` and `UNKNOWN` are answers, and both are exit codes.
    """
    request = QuoteRequest(instrument=args.instrument, contract=args.contract)
    try:
        channel = open_pipe(args.pipe, timeout=args.timeout)
        try:
            quote = read_snapshot(channel, request)
        finally:
            channel.close()
    except HistoryError as exc:
        raise UsageError(str(exc)) from None
    verdict = assess_quote(quote, max_age_seconds=args.max_age)
    if args.json:
        payload = {"quote": quote.as_dict(), "verdict": verdict.as_dict()}
        pathlib.Path(args.json).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(render_quote(quote, verdict))
    if verdict.status != "FRESH":
        print(
            f"\nthis is not a tradable price: {verdict.status}. Run `qrconnect quotes` again "
            "when the add-on has a fresh tick."
        )
    return verdict.exit_code


def cmd_calendar(args: argparse.Namespace) -> int:
    """Show what a trading-hours template claims for a window of days."""
    import datetime as dt

    if args.list:
        directory = _template_dir()
        names = sorted(path.stem for path in directory.glob("*.json")) if directory.is_dir() else []
        print("shipped templates (pass the name, with or without .json):")
        for name in names:
            print(f"  {name}")
        return EXIT_OK

    if not args.file:
        raise UsageError("give a calendar file or a shipped template name (--list shows them)")
    path = pathlib.Path(args.file)
    if not path.exists():
        name = args.file if args.file.endswith(".json") else f"{args.file}.json"
        candidate = _template_dir() / name
        if not candidate.exists():
            raise UsageError(
                f"calendar does not exist: {path} (and {name} is not a shipped template; "
                "`qrconnect calendar --list` shows them)"
            )
        path = candidate
    calendar = Calendar.from_dict(json.loads(path.read_text(encoding="utf-8")))
    try:
        first = dt.date.fromisoformat(args.start) if args.start else dt.date.today()
        last = dt.date.fromisoformat(args.end) if args.end else first + dt.timedelta(days=13)
    except ValueError as exc:
        raise UsageError(f"--start/--end must be YYYY-MM-DD ({exc})") from None
    if last < first:
        raise UsageError("--end is before --start")
    summary = summarise_calendar(calendar, first, last)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(render_calendar(summary))
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    dataset = pathlib.Path(args.dataset)
    reference = load_reference_csv(pathlib.Path(args.reference), args.tz)
    result = compare(
        dataset,
        reference,
        contract=args.contract,
        tolerance=args.tolerance,
        volume_tolerance=args.volume_tolerance,
    )
    print(f"reference rows {result.get('reference_rows', 0)}")
    print(f"dataset rows   {result.get('dataset_rows', 0)}")
    print(f"matched        {result.get('matched_rows', 0)} ({result.get('match_rate', 0):.1%})")
    print(f"best offset    {result.get('best_offset_minutes', 0)} min")
    print(f"status         {result['status']}")
    if result["summary"]:
        print("differences    " + ", ".join(f"{k}={v}" for k, v in sorted(result["summary"].items())))
    for finding in result["findings"]:
        print(f"  [{finding['severity']}] {finding['code']}: {finding['detail']}")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return _status_exit(result["status"])


def _formats(raw: str) -> tuple[str, ...]:
    wanted = tuple(part.strip() for part in raw.split(",") if part.strip())
    unknown = [part for part in wanted if part not in ("parquet", "csv")]
    if unknown or not wanted:
        raise UsageError(f"--format must be parquet, csv or parquet,csv (got {raw!r})")
    return wanted


def _iter_source(path: pathlib.Path) -> Iterator[dict[str, Any]]:
    """Stream the source CSV through the shared reader, so a queued job reads it the same way."""
    return iter_csv(path)


def _store(args: argparse.Namespace) -> JobStore:
    state = pathlib.Path(args.state) if getattr(args, "state", None) else None
    return JobStore(state)


def _print_job(job: dict[str, Any]) -> None:
    view = describe(job)
    print(f"job       {view['job_id']}   {view['state']}")
    print(f"kind      {view['kind']}   attempts {view['attempts']}")
    print(f"source    {view['source']}")
    print(f"out       {view['out']}")
    if view["dataset_id"]:
        print(f"dataset   {view['dataset_id']}   quality {view['quality_status']}")
    if view["rows"] is not None:
        print(f"progress  {view['rows']} rows in {view['partitions']} partitions")
    if view["error"]:
        print(f"error     {view['error']}")
    history = job.get("history") or []
    if history:
        print(f"last      {history[-1]['note']}")


def _job_exit(job: dict[str, Any]) -> int:
    """A job is only as good as its dataset; a stopped job is a failure for the caller."""
    if job["state"] != JOB_COMPLETE:
        return EXIT_FAIL
    result = job.get("result") or {}
    return _status_exit(str(result.get("quality_status") or UNKNOWN))


def cmd_jobs_submit(args: argparse.Namespace) -> int:
    store = _store(args)
    request = JobRequest(
        source=pathlib.Path(args.csv),
        out=pathlib.Path(args.out),
        kind="ticks" if args.kind == "tick" else "bars",
        tz=args.tz,
        timeframe=args.timeframe,
        semantics=args.semantics,
        formats=_formats(args.format),
        calendar_file=pathlib.Path(args.calendar) if args.calendar else None,
        start=args.start,
        end=args.end,
        resume=args.resume,
        dataset_id=args.dataset_id,
    )
    job = store.submit(request)
    print(f"queued    {job['job_id']}")
    print(f"state     {job['state']}")
    print(f"source    {job['request']['csv']}")
    print(f"out       {job['request']['out']}")
    space = job["space"]
    print(
        f"space     {space['free_bytes_at_submit']:,} bytes free, source {space['source_bytes']:,} bytes"
        f"{'' if space['lower_bound_ok'] else '  (INSUFFICIENT)'}"
    )
    if not space["comfortable"]:
        print("          note: free space is below twice the source size; the export may not fit")
    print(f"\nrun it with: qrconnect jobs run --state {store.root}")
    return EXIT_OK


def cmd_jobs_list(args: argparse.Namespace) -> int:
    store = _store(args)
    jobs = store.jobs()
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(jobs, indent=2) + "\n", encoding="utf-8")
        print(f"{len(jobs)} job(s) written to {args.json}")
        return EXIT_OK
    if not jobs:
        print(f"no jobs in {store.root}")
        return EXIT_OK
    print(f"{'job':<18}{'state':<13}{'rows':>10}  out")
    for job in jobs:
        view = describe(job)
        rows = "" if view["rows"] is None else f"{view['rows']:,}"
        print(f"{view['job_id']:<18}{view['state']:<13}{rows:>10}  {view['out']}")
    return EXIT_OK


def cmd_jobs_show(args: argparse.Namespace) -> int:
    store = _store(args)
    job = store.get(args.job_id)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
        print(f"job {job['job_id']} written to {args.json}")
        return EXIT_OK
    _print_job(job)
    print("\nhistory")
    for entry in job.get("history", []):
        print(f"  {entry['state']:<12} {entry['note']}")
    return EXIT_OK


def cmd_jobs_run(args: argparse.Namespace) -> int:
    store = _store(args)
    jobs: list[dict[str, Any]] = []
    while len(jobs) < args.max:
        job = store.run_next()
        if job is None:
            break
        jobs.append(job)
        _print_job(job)
        print()
        if job["state"] != JOB_COMPLETE:
            break
    if not jobs:
        print(f"nothing queued in {store.root}")
        return EXIT_OK
    return _job_exit(jobs[-1])


def cmd_jobs_resume(args: argparse.Namespace) -> int:
    store = _store(args)
    job = store.resume(args.job_id)
    print(f"job       {job['job_id']}   {job['state']} (checksummed partitions will be skipped)")
    return EXIT_OK


def cmd_jobs_cancel(args: argparse.Namespace) -> int:
    store = _store(args)
    job = store.cancel(args.job_id)
    _print_job(job)
    return EXIT_OK


def cmd_jobs_recover(args: argparse.Namespace) -> int:
    store = _store(args)
    changed = store.recover()
    if not changed:
        print("no orphaned jobs: every RUNNING job still holds its lock")
        return EXIT_OK
    for job in changed:
        print(f"{job['job_id']}  {job['state']}  {(job.get('history') or [{}])[-1].get('note', '')}")
    print("\nresume a job explicitly; recovery never reruns one on its own")
    return EXIT_OK


def cmd_export(args: argparse.Namespace) -> int:
    source = pathlib.Path(args.csv)
    rows = _iter_source(source)
    calendar = None
    if args.calendar:
        calendar = Calendar.from_dict(json.loads(pathlib.Path(args.calendar).read_text(encoding="utf-8")))

    if args.kind == "tick":
        tick_manifest = export_ticks(
            rows,
            pathlib.Path(args.out),
            source=source,
            tz=args.tz,
            calendar=calendar,
            start=args.start,
            end=args.end,
            resume=args.resume,
        )
        report_path = pathlib.Path(args.out) / "quality_report.json"
        tick_report = json.loads(report_path.read_text(encoding="utf-8"))
        print(render_text(tick_report))
        counts = tick_manifest["counts"]
        print(
            f"\n{counts['exported_rows']} ticks in {counts['partitions']} partitions "
            f"({tick_manifest['export_status']})"
        )
        print(f"dataset   {pathlib.Path(args.out).resolve()}")
        print(f"dataset_id {tick_manifest['dataset_id']}   job {tick_manifest['export_job_id']}")
        _log().info(
            "export.finished",
            "tick export written",
            dataset=pathlib.Path(args.out).name,
            rows=counts["exported_rows"],
            partitions=counts["partitions"],
            status=tick_report["summary"]["status"],
        )
        return _status_exit(tick_report["summary"]["status"])

    request = ExportRequest(
        source=source,
        out=pathlib.Path(args.out),
        tz=args.tz,
        timeframe=args.timeframe,
        semantics=args.semantics,
        formats=_formats(args.format),
        calendar=calendar,
        start=args.start,
        end=args.end,
        resume=args.resume,
        job_id=args.job_id,
        dataset_id=args.dataset_id,
    )
    manifest = export_rows(rows, request)
    report_path = pathlib.Path(args.out) / "quality_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    print(render_text(report))
    counts = manifest["counts"]
    print(
        f"\n{counts['exported_rows']} rows in {counts['partitions']} partitions "
        f"({manifest['export_status']}), formats: {', '.join(manifest['request']['formats'])}"
    )
    print(f"dataset   {pathlib.Path(args.out).resolve()}")
    print(f"dataset_id {manifest['dataset_id']}   job {manifest['export_job_id']}")
    _log().info(
        "export.finished",
        "bar export written",
        dataset=pathlib.Path(args.out).name,
        rows=counts["exported_rows"],
        partitions=counts["partitions"],
        status=report["summary"]["status"],
    )
    return _status_exit(report["summary"]["status"])


def cmd_executions(args: argparse.Namespace) -> int:
    """Import native fills, de-duplicate them, and derive round-trips as separate files."""
    source = pathlib.Path(args.csv)
    rows = read_executions_csv(source, tz=args.tz)
    report = write_executions(
        pathlib.Path(args.out),
        rows,
        source_path=source,
        tz=args.tz,
        derive_trades=not args.no_trades,
    )
    summary = report["summary"]
    print(f"dataset   {pathlib.Path(args.out).resolve()}")
    print(f"dataset_id {report['dataset_id']}   ruleset {report['ruleset_version']}")
    print(f"status    {summary['status']}")
    print(
        f"fills     {summary['executions']} written, {summary['duplicates_collapsed']} duplicates collapsed, "
        f"{summary['conflicts']} conflicting ids, {summary['invalid_rows']} invalid"
    )
    print(f"accounts  {summary['accounts']}   derived round-trips {summary['trades']}")
    if report["findings"]:
        print()
        for finding in report["findings"]:
            print(f"{finding['code']:<28} {finding['severity']:<6} {finding['detail']}")
    return _status_exit(summary["status"])


def cmd_positions(args: argparse.Namespace) -> int:
    """Import a broker position snapshot and write it as a dataset with manifest."""
    source = pathlib.Path(args.csv)
    rows = read_positions_csv(source, tz=args.tz)
    report = write_positions(
        pathlib.Path(args.out), rows, source_path=source, tz=args.tz, job_id=args.job_id
    )
    summary = report["summary"]
    print(f"dataset   {pathlib.Path(args.out).resolve()}")
    print(f"dataset_id {report['dataset_id']}   job {report['import_job_id']}")
    print(f"status    {summary['status']}   completeness {summary['completeness']}")
    print(
        f"positions {summary['positions']} written, {summary['duplicates_collapsed']} duplicates collapsed, "
        f"{summary['conflicts']} conflicting, {summary['invalid_rows']} refused"
    )
    print(f"accounts  {summary['accounts']}")
    if report["findings"]:
        print()
        for finding in report["findings"]:
            print(f"{finding['code']:<30} {finding['severity']:<6} {finding['detail']}")
    return _status_exit(summary["status"])


def cmd_accounts(args: argparse.Namespace) -> int:
    """Import broker account snapshots and write them as a dataset with manifest."""
    source = pathlib.Path(args.csv)
    rows = read_accounts_csv(source, tz=args.tz)
    report = write_accounts(
        pathlib.Path(args.out), rows, source_path=source, tz=args.tz, job_id=args.job_id
    )
    summary = report["summary"]
    print(f"dataset   {pathlib.Path(args.out).resolve()}")
    print(f"dataset_id {report['dataset_id']}   job {report['import_job_id']}")
    print(f"status    {summary['status']}   completeness {summary['completeness']}")
    print(
        f"snapshots {summary['snapshots']} written, {summary['duplicates_collapsed']} duplicates collapsed, "
        f"{summary['conflicts']} conflicting, {summary['invalid_rows']} refused"
    )
    print(f"accounts  {summary['accounts']}")
    if report["findings"]:
        print()
        for finding in report["findings"]:
            print(f"{finding['code']:<30} {finding['severity']:<6} {finding['detail']}")
    return _status_exit(summary["status"])


def cmd_roll_plan(args: argparse.Namespace) -> int:
    """Show what the roll rule decides, before a derived series is written."""
    plan = roll_plan(
        pathlib.Path(args.dataset),
        rule=args.rule,
        roll_days=args.roll_days,
        contracts_file=pathlib.Path(args.contracts) if args.contracts else None,
        tz=args.tz,
    )
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print(f"roll plan  {plan['dataset']}  (instrument {plan['instrument']}, rule {plan['rule']})")
    print()
    print(f"{'contract':<16}{'bars':>8}{'sessions':>10}{'first day':>13}{'last day':>13}{'volume':>14}")
    for entry in plan["contracts"]:
        print(
            f"{entry['contract']:<16}{entry['bars']:>8,}{entry['sessions']:>10}"
            f"{entry['first_day']:>13}{entry['last_day']:>13}{entry['volume']:>14,}"
        )
    print()
    if not plan["rolls"]:
        print("no roll: one contract covers the whole dataset")
        return EXIT_OK
    print(f"rolls ({len(plan['rolls'])})")
    for roll in plan["rolls"]:
        print(f"  {roll['day']}  {roll['from']} → {roll['to']}   {roll['reason']}")
    print()
    print(plan["note"])
    return EXIT_OK


def cmd_reconcile(args: argparse.Namespace) -> int:
    """Compare the dataset's fills with the broker's statement; write a report, never a dataset."""
    key = tuple(part.strip() for part in args.key.split(",") if part.strip())
    if not key:
        raise UsageError("--key needs at least one column name")
    report = reconcile(
        pathlib.Path(args.dataset),
        pathlib.Path(args.statement),
        tz=args.tz,
        key=key,
        price_tolerance=args.price_tolerance,
        quantity_tolerance=args.quantity_tolerance,
        time_tolerance_us=int(args.time_tolerance * 1_000_000),
        commission_tolerance=args.commission_tolerance,
        complete_statement=args.complete_statement,
        report_path=pathlib.Path(args.report) if args.report else None,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for line in render_reconcile(report):
            print(line)
    return _status_exit(report["summary"]["status"])


def cmd_continuous(args: argparse.Namespace) -> int:
    manifest = build_continuous(
        pathlib.Path(args.dataset),
        pathlib.Path(args.out),
        rule=args.rule,
        roll_days=args.roll_days,
        contracts_file=pathlib.Path(args.contracts) if args.contracts else None,
        tz=args.tz,
        timeframe=args.timeframe,
    )
    derived = manifest["derived"]
    print(f"derived series  {manifest['dataset_id']}")
    print(f"rule            {derived['rule']} (roll at {derived['roll_at']})")
    print(f"contracts       {', '.join(derived['contracts'])}")
    print(f"rows            {manifest['counts']['exported_rows']}")
    for roll in derived["rolls"]:
        print(f"  roll {roll['day']}  {roll['from']} -> {roll['to']}  ({roll['reason']})")
    print(f"back-adjusted   {derived['back_adjusted']}")
    print(f"\nwritten to {pathlib.Path(args.out).resolve()}")
    return EXIT_OK


def cmd_release_bundle(args: argparse.Namespace) -> int:
    """Build the downloadable bundle; it installs a wheel and ships the NT8 sources, nothing else."""
    summary = build_release_bundle(
        pathlib.Path(args.out),
        repo_root=pathlib.Path(args.root),
        wheel=pathlib.Path(args.wheel) if args.wheel else None,
        sdist=pathlib.Path(args.sdist) if args.sdist else None,
        version=args.version,
        commit=args.commit,
    )
    for line in render_release_bundle(summary):
        print(line)
    return EXIT_OK


def cmd_site(args: argparse.Namespace) -> int:
    """Build the public site; refuse when a shipped claim has no evidence."""
    summary = build_site(
        pathlib.Path(args.out) if args.out else pathlib.Path("."),
        root=pathlib.Path(args.root),
        claims_path=pathlib.Path(args.claims) if args.claims else None,
        check_only=args.check,
    )
    for line in render_site(summary):
        print(line)
    return EXIT_OK


def cmd_types(args: argparse.Namespace) -> int:
    """Generate (or check) the language bindings for the data contracts."""
    try:
        schema_dir = find_schema_dir(pathlib.Path(args.schemas) if args.schemas else None)
        schemas = load_schemas(schema_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    root = pathlib.Path(args.root) if args.root else _repo_root_for(schema_dir)
    if args.check:
        problems = check_outputs(root, schemas)
        for line in problems:
            print(line)
        if problems:
            print(
                f"{len(problems)} binding(s) no longer match {schema_dir} — run `qrconnect types` "
                "and commit the result",
                file=sys.stderr,
            )
            return EXIT_USAGE
        print(f"{len(schemas)} schemas, both bindings match")
        return EXIT_OK
    written = write_outputs(root, schemas)
    for path in written:
        print(f"wrote {path} ({len(schemas)} schemas)")
    return EXIT_OK


def cmd_pair(args: argparse.Namespace) -> int:
    """The optional QRIL connection. Local half only: no handshake exists in this release."""
    command = getattr(args, "pair_command", None)
    if command is None:
        raise UsageError(
            "the pairing exchange is not implemented in this release: there is no endpoint "
            "contract yet, so nothing was sent. Available now: `pair status`, `pair adopt "
            "--endpoint URL --token-file FILE` (a token obtained out of band) and `pair revoke`."
        )
    if command == "status":
        record = qril_status(state=pathlib.Path(args.state) if args.state else None)
        for line in render_pairing(record):
            print(line)
        return EXIT_OK
    if command == "adopt":
        token = read_token_file(pathlib.Path(args.token_file))
        record = qril_adopt(
            endpoint=args.endpoint,
            token=token,
            account_id=args.account,
            scopes=tuple(args.scope or ["datasets:read"]),
            ttl_days=args.ttl_days,
            dev=args.dev,
            state=pathlib.Path(args.state) if args.state else None,
        )
        for line in render_pairing(record):
            print(line)
        return EXIT_OK
    if command == "revoke":
        record = qril_revoke(state=pathlib.Path(args.state) if args.state else None)
        for line in render_pairing(record):
            print(line)
        print(record["note"])
        return EXIT_OK
    raise UsageError(f"unknown pair command {command!r}")


def cmd_qril_prepare(args: argparse.Namespace) -> int:
    """Stage one dataset for the DataVault. Registered members only; no upload."""
    summary = qril_prepare(
        pathlib.Path(args.dataset),
        pathlib.Path(args.out),
        include_data=args.include_data,
        state=pathlib.Path(args.state) if args.state else None,
    )
    for line in render_prepare(summary):
        print(line)
    return EXIT_OK


def cmd_rollover(args: argparse.Namespace) -> int:
    """Describe and check the seams of a continuous series; never adjust anything."""
    result = rollover_report(
        pathlib.Path(args.dataset), tz=args.tz, max_gap_points=args.max_gap_points
    )
    if args.report:
        path = pathlib.Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for line in render_rollover(result):
            print(line)
    return _status_exit(result["summary"]["status"])


def cmd_serve(args: argparse.Namespace) -> int:
    values = config_module.effective()
    token_file = pathlib.Path(args.token_file) if args.token_file else None
    state_root = pathlib.Path(values["state_dir"]) if values["state_dir"] else None
    jobs_root = pathlib.Path(args.state) if getattr(args, "state", None) else None
    if jobs_root is None and state_root is not None:
        # A configured state root means the queue lives below it, next to logs/ and config.json.
        jobs_root = state_root / "jobs"
    port = args.port if args.port is not None else int(values["api_port"])
    pipe = getattr(args, "pipe", None) or str(values["addon_pipe"])
    wants_worker = bool(getattr(args, "worker", True))
    server, thread = serve_in_background(
        pathlib.Path(args.root),
        args.host,
        port,
        token_file,
        jobs_root,
        pipe,
        state_root=state_root,
        worker=wants_worker,
    )
    print(
        f"qril-connect API on {address_of(server)}  (loopback, bearer token required; "
        f"queue worker {'running' if wants_worker else 'off'})",
        flush=True,
    )
    print(
        "endpoints: /v1/health  /v1/datasets  /v1/datasets/<name>/manifest  /v1/quality/<name>"
        "  /v1/jobs  /v1/jobs/<id>  /v1/sources  /v1/openapi.json",
        flush=True,
    )
    print(
        "writes: POST /v1/jobs (create an export), POST /v1/jobs/<id>/cancel|resume"
        "  — nothing here can place an order",
        flush=True,
    )
    pair_url = server.pair_url
    if pair_url:
        # Flushed immediately: a URL that sits in a buffer for four kilobytes is not a URL the
        # user can open. The window is printed as the value it actually is — a hard-coded "120 s"
        # was wrong the moment QRCONNECT_PAIR_TTL widened it.
        ttl = int(server.pair_expires - time.time())
        print(
            f"control centre: {pair_url}  (single use, valid for {ttl} s; the page then uses a cookie)",
            flush=True,
        )
    print_auth(server, token_file)
    log = _log(roots=[pathlib.Path(args.root)])
    log.info(
        "agent.started",
        "control centre listening",
        address=address_of(server),
        root=pathlib.Path(args.root).name,
        pipe=pipe,
    )
    try:
        thread.join()
    except KeyboardInterrupt:
        server.shutdown()
    log.info("agent.stopped", "control centre stopped", address=address_of(server))
    return EXIT_OK


def cmd_agent(args: argparse.Namespace) -> int:
    """The same server as `serve`, resolved from the configuration and opened as a page.

    The difference is not the server — it is who starts it. A shortcut, the frozen
    `qril-connect-agent.exe` and `apps/control-center/launcher.*` all end up here, so there is
    exactly one place that decides the roots, the port and the pairing URL (`agent.py`).
    """
    from .agent import launch
    from .agent import plan as agent_plan

    chosen = agent_plan(
        root=args.root,
        host=args.host,
        port=args.port,
        state=args.state,
        token_file=args.token_file,
        pipe=args.pipe,
    )
    return launch(chosen, open_browser=not args.no_browser)


def cmd_logs(args: argparse.Namespace) -> int:
    """The event log: what happened, when, and with which fields — token already removed."""
    level = None
    if args.level:
        try:
            level = parse_log_level(args.level)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    report = read_log(args.state, limit=args.tail, level=level, event=args.event)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for line in render_log(report):
            print(line)
    return EXIT_OK


def cmd_resources(args: argparse.Namespace) -> int:
    """Measured consumption: this process, the dataset and state directories, the exports."""
    state_root = pathlib.Path(args.state) if args.state else config_module.state_root()
    picture = resources_module.snapshot(
        args.root,
        state_root=state_root,
        include_process=not args.no_process,
        deadline_seconds=args.deadline,
    )
    if args.json:
        print(json.dumps(picture, indent=2, sort_keys=True))
    else:
        for line in resources_module.render(picture):
            print(line)
    return EXIT_OK


def cmd_guard(args: argparse.Namespace) -> int:
    """The order policy: show what would happen, or write the file that decides it."""
    path = pathlib.Path(args.policy) if args.policy else None
    try:
        current, problems, consulted = policy_module.read(path)
    except policy_module.PolicyError as exc:
        raise UsageError(str(exc)) from exc

    if args.guard_command == "write":
        merged = policy_module.from_arguments(
            {} if args.fresh else current,
            enabled=True if args.enable else (False if args.disable else None),
            dry_run=True if args.dry_run else (False if args.no_dry_run else None),
            sim_only=False if args.allow_live_accounts else None,
            accounts=args.account or None,
            max_quantity=args.max_quantity,
            max_notional=args.max_notional,
            max_orders_per_minute=args.max_orders_per_minute,
        )
        problems = policy_module.check(merged)
        if problems:
            for problem in problems:
                print(f"refused: {problem}", file=sys.stderr)
            return EXIT_USAGE
        target = policy_module.write(path, merged)
        print(f"policy written: {target}  (mode 0600 where the platform has one)")
        print(f"  {policy_module.verdict(merged, problems)}")
        return EXIT_OK

    if args.json:
        print(json.dumps({"path": consulted, "exists": pathlib.Path(consulted).exists(), "policy": current, "problems": problems}, indent=2, sort_keys=True))
    else:
        for line in policy_module.render(current, consulted, problems, exists=pathlib.Path(consulted).exists()):
            print(line)
    return EXIT_OK if not problems else EXIT_USAGE


def cmd_config(args: argparse.Namespace) -> int:
    """Validate the configuration file and print the effective value of every declared key."""
    try:
        resolved = config_module.resolve(path=pathlib.Path(args.config) if args.config else None)
    except config_module.ConfigError as exc:
        raise UsageError(str(exc)) from exc
    if args.json:
        print(json.dumps(resolved, indent=2, sort_keys=True))
    else:
        for line in config_module.render(resolved):
            print(line)
    return EXIT_OK if not resolved["problems"] else EXIT_USAGE


def cmd_mock(args: argparse.Namespace) -> int:
    """Serve a synthetic dataset so an API client can be built without NinjaTrader."""
    token_file = pathlib.Path(args.token_file) if args.token_file else None
    with tempfile.TemporaryDirectory(prefix="qrconnect-mock-") as tmp:
        paths = build_demo(pathlib.Path(tmp))
        for path in paths.values():
            validate_dataset(path)
        server, thread = serve_in_background(pathlib.Path(tmp), args.host, args.port, token_file)
        print(f"mock server on {address_of(server)}  (synthetic data, deleted on exit)")
        print(f"datasets: {', '.join(sorted(paths))}")
        print_auth(server, token_file)
        try:
            thread.join()
        except KeyboardInterrupt:
            server.shutdown()
    return EXIT_OK


def cmd_mcp(args: argparse.Namespace) -> int:
    return serve_stdio(pathlib.Path(args.root))


def cmd_manifest(args: argparse.Namespace) -> int:
    problems = verify_manifest(pathlib.Path(args.dataset))
    if not problems:
        print("manifest OK: every recorded checksum matches")
        return EXIT_OK
    for problem in problems:
        print(f"FAIL {problem}")
    return EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qrconnect",
        description="NinjaTrader history to research-ready parquet — with a quality report you can audit.",
    )
    parser.add_argument("--version", action="version", version=f"qril-connect {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_version = sub.add_parser("version", help="print version and schema version")
    p_version.set_defaults(func=cmd_version)

    p_doctor = sub.add_parser("doctor", help="check this installation and state what is missing")
    p_doctor.add_argument("--root", help="optional dataset root to check")
    p_doctor.set_defaults(func=cmd_doctor)

    p_demo = sub.add_parser("demo", help="generate the synthetic demo dataset (no NinjaTrader needed)")
    p_demo.add_argument("--out", default="qril-connect-demo")
    p_demo.set_defaults(func=cmd_demo)

    p_val = sub.add_parser("validate", help="check a dataset and write a quality report")
    p_val.add_argument("dataset")
    p_val.add_argument("--calendar", help="session calendar JSON (default: dataset/calendar.json)")
    p_val.add_argument("--tz", default="America/New_York", help="zone used for day boundaries")
    p_val.add_argument("--json", help="write the report here instead of dataset/quality_report.json")
    p_val.add_argument("--html", help="also write an HTML report here")
    p_val.add_argument("--quiet", action="store_true")
    p_val.set_defaults(func=cmd_validate)

    p_depth = sub.add_parser("depth", help="measure what a source holds, per contract, before any export")
    p_depth.add_argument("--csv", required=True, help="source CSV (NinjaTrader export)")
    p_depth.add_argument("--tz", default=None, help="IANA zone of the rows and of day boundaries")
    p_depth.add_argument("--start", help="measure only from this local date (YYYY-MM-DD)")
    p_depth.add_argument("--end", help="measure only up to this local date (YYYY-MM-DD)")
    p_depth.add_argument("--json", help="also write the measurement here")
    p_depth.set_defaults(func=cmd_depth)

    p_hist = sub.add_parser(
        "history",
        help="pull history from the NT8 add-on over the named pipe (no CSV step)",
    )
    p_hist.add_argument("--pipe", required=True, help="pipe name (e.g. qril-connect) or full path")
    p_hist.add_argument("--instrument", required=True, help="root symbol, e.g. ES")
    p_hist.add_argument("--contract", required=True, help="full contract, e.g. 'ES 12-26'")
    p_hist.add_argument("--start", required=True, help="first exchange day (YYYY-MM-DD)")
    p_hist.add_argument("--end", required=True, help="last exchange day (YYYY-MM-DD)")
    p_hist.add_argument("--kind", default="minute", choices=["minute", "tick", "day"])
    p_hist.add_argument("--timeframe", default="1m", help="timeframe to record in the dataset")
    p_hist.add_argument("--tz", default="UTC", help="IANA zone for day partitions")
    p_hist.add_argument(
        "--calendar",
        help="session calendar JSON or shipped template for the exchange window "
        "(default: bundled CME equity-index ETH template for known equity-index roots)",
    )
    p_hist.add_argument("--max-rows", type=int, default=5000, help="rows per block the agent accepts")
    p_hist.add_argument("--timeout", type=float, default=30.0, help="connect timeout in seconds")
    p_hist.add_argument("--out", help="dataset directory; without it the pull only measures")
    p_hist.add_argument("--formats", default="parquet", help="parquet, csv or both")
    p_hist.add_argument("--job-id", help="job id to record in the manifest")
    p_hist.add_argument("--dataset-id", help="dataset id to record in the manifest")
    p_hist.add_argument("--json", help="write the pull summary here")
    p_hist.set_defaults(func=cmd_history)

    p_addon = sub.add_parser(
        "addon",
        help="ask the add-on on the other end of the pipe what it is and what it can do",
    )
    p_addon.add_argument("--pipe", required=True, help="pipe name (e.g. qril-connect) or full path")
    p_addon.add_argument(
        "--require",
        default="",
        help="comma-separated capabilities that must be offered (history, quotes)",
    )
    p_addon.add_argument("--timeout", type=float, default=10.0, help="connect timeout in seconds")
    p_addon.add_argument("--json", help="write the report here")
    p_addon.set_defaults(func=cmd_addon)

    p_quotes = sub.add_parser(
        "quotes",
        help="read one price snapshot from the add-on (an answer to a question, never a stream)",
    )
    p_quotes.add_argument("--pipe", required=True, help="pipe name (e.g. qril-connect) or full path")
    p_quotes.add_argument("--instrument", required=True, help="root symbol, e.g. ES")
    p_quotes.add_argument("--contract", required=True, help="full contract, e.g. 'ES 12-26'")
    p_quotes.add_argument("--timeout", type=float, default=30.0, help="connect timeout in seconds")
    p_quotes.add_argument(
        "--max-age",
        type=float,
        default=DEFAULT_MAX_AGE_SECONDS,
        help="how old the price may be at the moment the add-on read it (seconds)",
    )
    p_quotes.add_argument("--json", help="write the snapshot and the verdict here")
    p_quotes.set_defaults(func=cmd_quotes)

    p_cal = sub.add_parser("calendar", help="show the sessions a trading-hours template claims")
    p_cal.add_argument("file", nargs="?", help="calendar JSON, or a shipped template name")
    p_cal.add_argument("--list", action="store_true", help="list the templates that ship with the package")
    p_cal.add_argument("--start", help="first local day (default today)")
    p_cal.add_argument("--end", help="last local day (default start + 13 days)")
    p_cal.add_argument("--json", help="write the full window here")
    p_cal.set_defaults(func=cmd_calendar)

    p_ver = sub.add_parser("verify", help="compare a dataset with an independent reference export")
    p_ver.add_argument("dataset")
    p_ver.add_argument("--reference", required=True, help="NinjaTrader export CSV of the same period")
    p_ver.add_argument("--contract")
    p_ver.add_argument("--tz", default="America/New_York", help="zone of the reference timestamps")
    p_ver.add_argument("--tolerance", type=float, default=1e-9, help="price tolerance (default exact)")
    p_ver.add_argument("--volume-tolerance", type=int, default=0)
    p_ver.add_argument("--json")
    p_ver.set_defaults(func=cmd_verify)

    p_exec = sub.add_parser(
        "executions",
        help="import fills (CSV), de-duplicate them, derive round-trips into trades/",
    )
    p_exec.add_argument("--csv", required=True, help="canonical executions CSV")
    p_exec.add_argument("--out", required=True, help="dataset directory to write")
    p_exec.add_argument("--tz", default="America/New_York", help="zone used for day partitions")
    p_exec.add_argument(
        "--no-trades",
        action="store_true",
        help="write native fills only, without the derived round-trip series",
    )
    p_exec.set_defaults(func=cmd_executions)

    p_pos = sub.add_parser(
        "positions",
        help="import a broker position snapshot (CSV) as a dataset, with manifest and report",
    )
    p_pos.add_argument("--csv", required=True, help="position snapshot CSV as the broker or NT8 reports it")
    p_pos.add_argument("--out", required=True, help="dataset directory to write")
    p_pos.add_argument(
        "--tz",
        default=None,
        help="zone for timestamps that carry no offset; without it such a row is refused, never guessed",
    )
    p_pos.add_argument("--job-id", default=None, help="import job id recorded in the manifest")
    p_pos.set_defaults(func=cmd_positions)

    p_acc = sub.add_parser(
        "accounts",
        help="import broker account snapshots (CSV) as a dataset, with manifest and report",
    )
    p_acc.add_argument("--csv", required=True, help="account snapshot CSV as the broker or NT8 reports it")
    p_acc.add_argument("--out", required=True, help="dataset directory to write")
    p_acc.add_argument(
        "--tz",
        default=None,
        help="zone for timestamps that carry no offset; without it such a row is refused, never guessed",
    )
    p_acc.add_argument("--job-id", default=None, help="import job id recorded in the manifest")
    p_acc.set_defaults(func=cmd_accounts)

    p_rec = sub.add_parser(
        "reconcile",
        help="compare a dataset's fills with a broker statement (reads only, writes a report)",
    )
    p_rec.add_argument("--dataset", required=True, help="dataset written by `qrconnect executions`")
    p_rec.add_argument("--statement", required=True, help="broker statement CSV")
    p_rec.add_argument("--tz", default="America/New_York", help="zone for zone-less statement timestamps")
    p_rec.add_argument(
        "--key",
        default="account_id,execution_id",
        help="comma-separated columns that identify one fill (default: account_id,execution_id)",
    )
    p_rec.add_argument("--price-tolerance", type=float, default=0.0, help="absolute price tolerance")
    p_rec.add_argument("--quantity-tolerance", type=float, default=1e-9, help="absolute quantity tolerance")
    p_rec.add_argument("--time-tolerance", type=float, default=1.0, help="fill-time tolerance in seconds")
    p_rec.add_argument(
        "--commission-tolerance", type=float, default=0.005, help="absolute commission tolerance"
    )
    p_rec.add_argument(
        "--complete-statement",
        action="store_true",
        help="the statement covers the dataset's whole period; a fill it does not list is then a failure",
    )
    p_rec.add_argument("--report", help="write the reconciliation report (JSON) to this path")
    p_rec.add_argument("--json", action="store_true", help="print the report instead of the summary")
    p_rec.set_defaults(func=cmd_reconcile)

    p_exp = sub.add_parser("export", help="export a canonical CSV to a partitioned dataset, with manifest")
    p_exp.add_argument("--csv", required=True)
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--tz", help="zone of local timestamps in the source")
    p_exp.add_argument("--timeframe", default="1m")
    p_exp.add_argument("--semantics", default="close", choices=["open", "close"])
    p_exp.add_argument("--format", default="parquet", help="parquet, csv, or parquet,csv (bars only)")
    p_exp.add_argument(
        "--kind",
        default="bar",
        choices=["bar", "tick"],
        help="record kind: bars (OHLCV) or ticks (last/bid/ask with price and volume)",
    )
    p_exp.add_argument("--calendar")
    p_exp.add_argument("--start", help="requested period start (YYYY-MM-DD): coverage is judged against it")
    p_exp.add_argument("--end", help="requested period end (YYYY-MM-DD)")
    p_exp.add_argument("--resume", action="store_true", help="skip partitions already recorded in the checkpoint")
    p_exp.add_argument("--job-id", help="override the derived export job id")
    p_exp.add_argument("--dataset-id", help="override the derived dataset id")
    p_exp.set_defaults(func=cmd_export)

    p_roll = sub.add_parser("roll-plan", help="show which contract is active when, and why — writes nothing")
    p_roll.add_argument("dataset")
    p_roll.add_argument("--rule", default="volume", choices=list(ROLL_RULES))
    p_roll.add_argument("--roll-days", type=int, default=5, help="calendar rule: sessions before expiry")
    p_roll.add_argument("--contracts", help="contracts.json with {contract, expiry}")
    p_roll.add_argument("--tz", default="America/New_York")
    p_roll.add_argument("--json", help="write the plan here")
    p_roll.set_defaults(func=cmd_roll_plan)

    p_cont = sub.add_parser("continuous", help="derive a continuous series from a dataset (never back-adjusted)")
    p_cont.add_argument("dataset")
    p_cont.add_argument("--out", required=True)
    p_cont.add_argument("--rule", default="volume", choices=list(ROLL_RULES))
    p_cont.add_argument("--roll-days", type=int, default=5, help="calendar rule: sessions before expiry")
    p_cont.add_argument("--contracts", help="contracts.json with {contract, expiry} for the calendar rule")
    p_cont.add_argument("--tz", default="America/New_York")
    p_cont.add_argument("--timeframe")
    p_cont.set_defaults(func=cmd_continuous)

    p_site = sub.add_parser(
        "site",
        help="build the public site from the repository; every shipped claim must have evidence",
    )
    p_site.add_argument("--out", help="output directory (omit with --check)")
    p_site.add_argument("--root", default=".", help="repository root (default: current directory)")
    p_site.add_argument("--claims", help="claims file (default: website/claims.json under --root)")
    p_site.add_argument("--check", action="store_true", help="validate the claims without writing pages")
    p_site.set_defaults(func=cmd_site)

    p_types = sub.add_parser(
        "types",
        help="generate (or --check) the Python and TypeScript bindings for the data contracts",
    )
    p_types.add_argument(
        "--root", help="repository root (default: the checkout the schemas were found in)"
    )
    p_types.add_argument("--schemas", help="schema directory (default: found next to the package)")
    p_types.add_argument(
        "--check",
        action="store_true",
        help="compare the checked-in bindings with the schemas; exit 1 when they are stale",
    )
    p_types.set_defaults(func=cmd_types)

    p_pair = sub.add_parser(
        "pair",
        help="optional QRIL connection: status, an out-of-band token, revoke (off by default)",
    )
    pair_sub = p_pair.add_subparsers(dest="pair_command")
    p_ps = pair_sub.add_parser("status", help="print the pairing state; a fingerprint, never the token")
    p_ps.add_argument("--state", help="state directory holding pairing.json (default: user state)")
    p_pa = pair_sub.add_parser("adopt", help="store a token obtained out of band, scoped and expiring")
    p_pa.add_argument("--endpoint", required=True, help="https://api.qril.io (qril.io and subdomains only)")
    p_pa.add_argument("--account", required=True, help="the registered qril.io account id")
    p_pa.add_argument("--token-file", required=True, help="file holding the token (mode 600 recommended)")
    p_pa.add_argument("--dev", action="store_true", help="allow loopback http for local development")
    p_pa.add_argument(
        "--scope",
        action="append",
        help="repeatable; the only scope this release knows is datasets:read",
    )
    p_pa.add_argument("--ttl-days", type=int, default=90, help="the record expires; default 90 days")
    p_pa.add_argument("--state", help="state directory holding pairing.json (default: user state)")
    p_pr = pair_sub.add_parser("revoke", help="delete the local pairing record")
    p_pr.add_argument("--state", help="state directory holding pairing.json (default: user state)")
    p_pair.set_defaults(func=cmd_pair)

    p_qp = sub.add_parser(
        "qril-prepare",
        help="stage one dataset for a QRIL DataVault import (metadata and checksums, no upload)",
    )
    p_qp.add_argument("--dataset", required=True, help="dataset written by this tool")
    p_qp.add_argument("--out", required=True, help="staging directory (must be empty or absent)")
    p_qp.add_argument("--include-data", action="store_true", help="copy the partitions, verifying checksums")
    p_qp.add_argument("--state", help="state directory holding pairing.json (default: user state)")
    p_qp.set_defaults(func=cmd_qril_prepare)

    p_ro = sub.add_parser(
        "rollover",
        help="report the contract rolls of a continuous series: seam, volumes, gaps, consistency",
    )
    p_ro.add_argument("--dataset", required=True, help="continuous dataset written by `qrconnect continuous`")
    p_ro.add_argument("--tz", default="America/New_York", help="zone used for the day boundary")
    p_ro.add_argument(
        "--max-gap-points",
        type=float,
        default=0.0,
        help="warn when the unadjusted gap across a roll exceeds this many points (0 = off)",
    )
    p_ro.add_argument("--report", help="write the rollover report (JSON) to this path")
    p_ro.add_argument("--json", action="store_true", help="print the report instead of the table")
    p_ro.set_defaults(func=cmd_rollover)

    p_rb = sub.add_parser(
        "release-bundle",
        help="build the download: wheel, installer, uninstaller, NinjaScript sources, checksums",
    )
    p_rb.add_argument("--out", required=True, help="directory for qril-connect-<version>-bundle.zip")
    p_rb.add_argument("--root", default=".", help="repository root (default: current directory)")
    p_rb.add_argument("--wheel", help="wheel to ship (default: newest in packages/sdk-python/dist)")
    p_rb.add_argument("--sdist", help="optional sdist to ship as well")
    p_rb.add_argument("--version", help="version string for the bundle name (default: the package's)")
    p_rb.add_argument("--commit", help="commit hash to record in the manifest, when known")
    p_rb.set_defaults(func=cmd_release_bundle)

    p_serve = sub.add_parser(
        "serve", help="local API and control centre (loopback only, bearer token); runs the queue"
    )
    p_serve.add_argument("root", help="directory containing datasets")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=None, help="default: api_port from the configuration, else 8765")
    p_serve.add_argument("--token-file", default=None, help="where the API token lives (default: user state dir)")
    p_serve.add_argument("--state", default=None, help="job state directory to expose (default: user state dir)")
    p_serve.add_argument(
        "--no-worker",
        dest="worker",
        action="store_false",
        help="queue jobs without running them (the CLI's 'qrconnect jobs run' does that instead)",
    )
    p_serve.add_argument(
        "--pipe",
        default=None,
        help="add-on pipe the control centre asks for connection state and price snapshots "
        "(default: addon_pipe from the configuration, else qril-connect)",
    )
    p_serve.set_defaults(func=cmd_serve, worker=True)

    p_agent = sub.add_parser(
        "agent",
        help="start the agent and open its control centre (the target a shortcut points at)",
    )
    p_agent.add_argument(
        "--root",
        default=None,
        help="dataset root (default: dataset_root from the configuration, else <state>/datasets)",
    )
    p_agent.add_argument("--host", default="127.0.0.1")
    p_agent.add_argument(
        "--port", type=int, default=None, help="default: api_port from the configuration, else 8765"
    )
    p_agent.add_argument(
        "--state",
        default=None,
        help="job state directory to expose (default: <state_dir>/jobs) — same meaning as for serve",
    )
    p_agent.add_argument("--token-file", default=None, help="where the API token lives (default: user state dir)")
    p_agent.add_argument(
        "--pipe", default=None, help="add-on pipe name (default: addon_pipe from the configuration)"
    )
    p_agent.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open the browser; print the single-use URL only (headless hosts)",
    )
    p_agent.set_defaults(func=cmd_agent)

    p_mock = sub.add_parser("mock", help="serve synthetic data for API client development")
    p_mock.add_argument("--host", default="127.0.0.1")
    p_mock.add_argument("--port", type=int, default=0)
    p_mock.add_argument("--token-file", default=None, help="where the API token lives (default: user state dir)")
    p_mock.set_defaults(func=cmd_mock)

    p_mcp = sub.add_parser("mcp", help="read-only MCP server over stdio (for agents)")
    p_mcp.add_argument("root", help="directory containing datasets")
    p_mcp.set_defaults(func=cmd_mcp)

    p_sup = sub.add_parser(
        "support-bundle",
        help="write a redacted ZIP to attach to a bug report (metadata only)",
    )
    p_sup.add_argument("--out", required=True, help="path of the .zip to write")
    p_sup.add_argument("--root", help="dataset root to summarise")
    p_sup.add_argument("--state", help="job state directory to summarise")
    p_sup.add_argument("--token-file", help="token file to look for and redact")
    p_sup.set_defaults(func=cmd_support_bundle)

    p_logs = sub.add_parser("logs", help="print the event log (redacted on write, bounded on disk)")
    p_logs.add_argument("--tail", type=int, default=50, help="how many entries, newest last (default 50)")
    p_logs.add_argument("--level", default=None, help="minimum severity: debug, info, warning, error")
    p_logs.add_argument("--event", default=None, help="only this event name, e.g. export.finished")
    p_logs.add_argument("--state", default=None, help="tool state root containing logs/ (default: user state)")
    p_logs.add_argument("--json", action="store_true", help="the report as JSON, fields included")
    p_logs.set_defaults(func=cmd_logs)

    p_res = sub.add_parser("resources", help="measure memory, disk and export statistics")
    p_res.add_argument("--root", default=None, help="dataset root to measure and summarise")
    p_res.add_argument("--state", default=None, help="tool state root to measure (default: user state)")
    p_res.add_argument("--deadline", type=float, default=2.0, help="seconds the disk walk may take (default 2)")
    p_res.add_argument("--no-process", action="store_true", help="skip this process's own memory and CPU")
    p_res.add_argument("--json", action="store_true", help="the measurement as JSON")
    p_res.set_defaults(func=cmd_resources)

    p_cfg = sub.add_parser("config", help="validate the configuration file and show effective values")
    p_cfg.add_argument("--config", default=None, help="path of the file (default: user state dir/config.json)")
    p_cfg.add_argument("--json", action="store_true", help="the resolved values with their source, as JSON")
    p_cfg.set_defaults(func=cmd_config)

    p_guard = sub.add_parser(
        "guard",
        help="the order policy: what the guard would do, and the file that decides it",
    )
    guard_sub = p_guard.add_subparsers(dest="guard_command", required=True)

    p_gs = guard_sub.add_parser("show", help="print the effective policy and its verdict (writes nothing)")
    p_gs.add_argument("--policy", default=None, help="path of the policy file (default: user state dir/policy.json)")
    p_gs.add_argument("--json", action="store_true", help="the policy as JSON, with the problems")
    p_gs.set_defaults(func=cmd_guard)

    p_gw = guard_sub.add_parser("write", help="write the policy file; changes only the values you name")
    p_gw.add_argument("--policy", default=None, help="path of the policy file (default: user state dir/policy.json)")
    p_gw.add_argument("--fresh", action="store_true", help="start from the fail-closed defaults instead of the current file")
    p_gw.add_argument("--enable", action="store_true", help="arm the order path (still a dry run unless --no-dry-run)")
    p_gw.add_argument("--disable", action="store_true", help="refuse every order")
    p_gw.add_argument("--dry-run", action="store_true", help="judge and log orders, send nothing")
    p_gw.add_argument("--no-dry-run", action="store_true", help="send orders that pass every rule")
    p_gw.add_argument(
        "--allow-live-accounts",
        action="store_true",
        help="sim_only = false — live accounts are no longer refused by the guard",
    )
    p_gw.add_argument("--account", action="append", metavar="ID", help="account id allowed to receive orders (repeatable)")
    p_gw.add_argument("--max-quantity", type=float, default=None, help="largest quantity per order (default 5)")
    p_gw.add_argument("--max-notional", type=float, default=None, help="quantity x price limit (default 5000)")
    p_gw.add_argument("--max-orders-per-minute", type=int, default=None, help="accepted orders per minute (default 20)")
    p_gw.set_defaults(func=cmd_guard)

    p_man = sub.add_parser("manifest", help="recompute every checksum recorded in a manifest")
    p_man.add_argument("dataset")
    p_man.set_defaults(func=cmd_manifest)

    p_jobs = sub.add_parser(
        "jobs",
        help="queue exports and run them as a worker; the queue survives the process",
    )
    jobs_sub = p_jobs.add_subparsers(dest="jobs_command", required=True)

    def add_state(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--state",
            help="state directory (default: user state dir, or $QRCONNECT_JOBS)",
        )

    p_js = jobs_sub.add_parser("submit", help="validate a request and put it in the queue")
    p_js.add_argument("--csv", required=True)
    p_js.add_argument("--out", required=True)
    p_js.add_argument("--kind", default="bar", choices=["bar", "tick"])
    p_js.add_argument("--tz", help="zone of local timestamps in the source")
    p_js.add_argument("--timeframe", default="1m")
    p_js.add_argument("--semantics", default="close", choices=["open", "close"])
    p_js.add_argument("--format", default="parquet", help="parquet, csv, or parquet,csv (bars only)")
    p_js.add_argument("--calendar")
    p_js.add_argument("--start")
    p_js.add_argument("--end")
    p_js.add_argument("--resume", action="store_true", help="extend an existing dataset")
    p_js.add_argument("--dataset-id")
    add_state(p_js)
    p_js.set_defaults(func=cmd_jobs_submit)

    p_jl = jobs_sub.add_parser("list", help="print the queue")
    p_jl.add_argument("--json", help="write the records here")
    add_state(p_jl)
    p_jl.set_defaults(func=cmd_jobs_list)

    p_jsh = jobs_sub.add_parser("show", help="one job, with its history")
    p_jsh.add_argument("job_id")
    p_jsh.add_argument("--json", help="write the record here")
    add_state(p_jsh)
    p_jsh.set_defaults(func=cmd_jobs_show)

    p_jr = jobs_sub.add_parser("run", help="run queued jobs, oldest first")
    p_jr.add_argument("--max", type=int, default=1, help="how many jobs to run (default 1)")
    add_state(p_jr)
    p_jr.set_defaults(func=cmd_jobs_run)

    p_jres = jobs_sub.add_parser("resume", help="requeue an unfinished job, skipping written partitions")
    p_jres.add_argument("job_id")
    add_state(p_jres)
    p_jres.set_defaults(func=cmd_jobs_resume)

    p_jc = jobs_sub.add_parser("cancel", help="cancel a queued job, or stop a running one after the block")
    p_jc.add_argument("job_id")
    add_state(p_jc)
    p_jc.set_defaults(func=cmd_jobs_cancel)

    p_jrec = jobs_sub.add_parser("recover", help="mark jobs whose worker died as INTERRUPTED")
    add_state(p_jrec)
    p_jrec.set_defaults(func=cmd_jobs_recover)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (UsageError, JobError) as exc:
        _log().error("cli.error", str(exc), command=getattr(args, "command", ""))
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except FileNotFoundError as exc:
        _log().error("cli.error", str(exc), command=getattr(args, "command", ""))
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
