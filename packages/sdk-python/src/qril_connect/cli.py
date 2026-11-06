"""Command line interface.

Exit codes are part of the contract, because CI and scripts depend on them:
  0  clean (PASS)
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
from typing import Any

from . import __version__
from .api import serve_in_background
from .demo import build_demo
from .io_parquet import write_bars_parquet
from .manifest import build_manifest, new_dataset_id, new_job_id, verify_manifest, write_manifest
from .model import (
    FAIL,
    PASS,
    SCHEMA_VERSION,
    UNKNOWN,
    Bar,
    Calendar,
    UsageError,
    utc_us,
)
from .quality import render_html, render_text, validate_dataset
from .verify import compare, load_reference_csv

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_FAIL = 2
EXIT_UNKNOWN = 3


def _status_exit(status: str) -> int:
    return {PASS: EXIT_OK, FAIL: EXIT_FAIL, UNKNOWN: EXIT_UNKNOWN}.get(status, EXIT_UNKNOWN)


def cmd_version(_: argparse.Namespace) -> int:
    print(f"qril-connect {__version__} (schema {SCHEMA_VERSION})")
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


def cmd_validate(args: argparse.Namespace) -> int:
    dataset = pathlib.Path(args.dataset)
    calendar = None
    if args.calendar:
        calendar = Calendar.from_dict(json.loads(pathlib.Path(args.calendar).read_text(encoding="utf-8")))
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


def cmd_export(args: argparse.Namespace) -> int:
    source = pathlib.Path(args.csv)
    rows = list(csv.DictReader(source.open(encoding="utf-8-sig")))
    if not rows:
        raise UsageError(f"no rows in {source}")
    has_us = "bar_utc_us" in rows[0]
    if not has_us and not args.tz:
        raise UsageError("a source without bar_utc_us needs --tz (IANA zone of the local times)")
    calendar = None
    if args.calendar:
        calendar = Calendar.from_dict(json.loads(pathlib.Path(args.calendar).read_text(encoding="utf-8")))

    job_id = new_job_id()
    contracts = sorted({row["contract"] for row in rows})
    dataset_id = new_dataset_id(rows[0]["instrument"], contracts)
    out = pathlib.Path(args.out)
    bars_dir = out / "bars"
    bars_dir.mkdir(parents=True, exist_ok=True)

    bars: list[Bar] = []
    for row in rows:
        stamp = (
            int(row["bar_utc_us"])
            if has_us
            else _local_time_us(row.get("time") or row.get("timestamp"), args.tz)
        )
        bars.append(
            Bar(
                instrument=row["instrument"],
                contract=row["contract"],
                timeframe=row.get("timeframe") or args.timeframe,
                timestamp_semantics=row.get("timestamp_semantics") or args.semantics,
                bar_utc_us=stamp,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=int(float(row["volume"])),
                is_partial=str(row.get("is_partial", "false")).lower() in ("1", "true", "yes"),
                session=row.get("session") or None,
                source=row.get("source") or "csv",
                dataset_id=dataset_id,
                export_job_id=job_id,
            )
        )

    files: list[dict[str, Any]] = []
    for contract in contracts:
        subset = [b for b in bars if b.contract == contract]
        facts = write_bars_parquet(bars_dir / f"{contract.replace(' ', '_')}.parquet", subset)
        facts.update({"contract": contract, "timeframe": args.timeframe, "price_type": None})
        files.append(facts)

    if calendar is not None:
        (out / "calendar.json").write_text(json.dumps(calendar.to_dict(), indent=2) + "\n", encoding="utf-8")

    report = validate_dataset(out, calendar=calendar, tz=args.tz or "UTC")
    (out / "quality_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    manifest = build_manifest(
        export_job_id=job_id,
        dataset_id=dataset_id,
        source={
            "kind": "csv",
            "path": str(source),
            "nt8_version": None,
            "provider": None,
            "timezone": args.tz or "UTC",
            "source_hash": None,
            "source_files": 1,
        },
        timestamp_semantics=args.semantics,
        files=files,
        counts={
            "source_rows": len(rows),
            "exported_rows": sum(f["rows"] for f in files),
            "rejected_rows": 0,
            "duplicate_rows": 0,
        },
        coverage={
            "status": report["summary"]["status"],
            "cells_total": report["summary"]["cells_total"],
            "cells_pass": report["summary"]["cells_pass"],
            "cells_fail": report["summary"]["cells_fail"],
            "cells_unknown": report["summary"]["cells_unknown"],
            "calendar": calendar.name if calendar else None,
        },
        quality_report="quality_report.json",
        requested_period={"start": args.start, "end": args.end} if args.start and args.end else None,
    )
    write_manifest(out, manifest)
    print(render_text(report))
    print(f"\ndataset written to {out.resolve()}")
    return _status_exit(report["summary"]["status"])


def _local_time_us(raw: str | None, tz: str | None) -> int:
    import datetime as dt
    from zoneinfo import ZoneInfo

    if not raw:
        raise UsageError("row without bar_utc_us and without a time column")
    if tz is None:
        raise UsageError("--tz is required for local timestamps")
    text = raw.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S"):
        try:
            naive = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return utc_us(naive.replace(tzinfo=ZoneInfo(tz)))
    raise UsageError(f"unrecognised timestamp {raw!r}")


def cmd_serve(args: argparse.Namespace) -> int:
    server, _thread = serve_in_background(pathlib.Path(args.root), args.host, args.port)
    host, port = server.server_address[:2]
    print(f"qril-connect API on http://{host}:{port}  (read-only, loopback)")
    print("endpoints: /v1/health  /v1/datasets  /v1/quality/<name>  /v1/openapi.json")
    try:
        _thread.join()
    except KeyboardInterrupt:
        server.shutdown()
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qrconnect",
        description="NinjaTrader history to research-ready parquet — with a quality report you can audit.",
    )
    parser.add_argument("--version", action="version", version=f"qril-connect {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_version = sub.add_parser("version", help="print version and schema version")
    p_version.set_defaults(func=cmd_version)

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

    p_ver = sub.add_parser("verify", help="compare a dataset with an independent reference export")
    p_ver.add_argument("dataset")
    p_ver.add_argument("--reference", required=True, help="NinjaTrader export CSV of the same period")
    p_ver.add_argument("--contract")
    p_ver.add_argument("--tz", default="America/New_York", help="zone of the reference timestamps")
    p_ver.add_argument("--tolerance", type=float, default=1e-9, help="price tolerance (default exact)")
    p_ver.add_argument("--volume-tolerance", type=int, default=0)
    p_ver.add_argument("--json")
    p_ver.set_defaults(func=cmd_verify)

    p_exp = sub.add_parser("export", help="export a canonical CSV to parquet, with manifest and report")
    p_exp.add_argument("--csv", required=True)
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--tz", help="zone of local timestamps in the source")
    p_exp.add_argument("--timeframe", default="1m")
    p_exp.add_argument("--semantics", default="close", choices=["open", "close"])
    p_exp.add_argument("--calendar")
    p_exp.add_argument("--start", help="requested period start (YYYY-MM-DD): coverage is judged against it")
    p_exp.add_argument("--end", help="requested period end (YYYY-MM-DD)")
    p_exp.set_defaults(func=cmd_export)

    p_serve = sub.add_parser("serve", help="read-only local API (loopback only)")
    p_serve.add_argument("root", help="directory containing datasets")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.set_defaults(func=cmd_serve)

    p_man = sub.add_parser("manifest", help="recompute every checksum recorded in a manifest")
    p_man.add_argument("dataset")
    p_man.set_defaults(func=cmd_manifest)

    return parser


def cmd_manifest(args: argparse.Namespace) -> int:
    problems = verify_manifest(pathlib.Path(args.dataset))
    if not problems:
        print("manifest OK: every recorded checksum matches")
        return EXIT_OK
    for problem in problems:
        print(f"FAIL {problem}")
    return EXIT_FAIL


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
