"""Tick data: trades and quotes, partitioned, deterministic, and judged as honestly as bars.

Ticks are not small bars, and treating them as such is how people lose the resolution they
exported the ticks for:

* Identity is not the timestamp. Several trades legitimately share one microsecond, so a
  duplicate is an exact repeat of ``(contract, price_type, utc_us, price, volume)`` — or, when
  the source provides one, a repeated ``sequence``.
* ``volume`` is 0 for quotes. Zero is a value, not a missing value.
* ``sequence`` is ``null`` when the source has none. It is never set to 0 as a stand-in.
* A tick carries no OHLC, so there is nothing to bound; the checks are price > 0,
  volume >= 0, monotonic time per (contract, price_type), and day presence against a calendar.

Layout mirrors the bar export, so one mental model covers both:

    <out>/ticks/<instrument>/<contract>/<YYYYMMDD>.parquet
    <out>/manifest.json         (written before the first data file)
    <out>/quality_report.json
"""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
import pathlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from ..io_parquet import sha256_file
from ..manifest import build_manifest, write_manifest
from ..model import (
    ERROR,
    FAIL,
    INFO,
    PASS,
    RULESET_VERSION,
    SCHEMA_VERSION,
    UNKNOWN,
    US_PER_DAY,
    WARN,
    Calendar,
    Cell,
    Finding,
    UsageError,
    day_in_tz,
    from_utc_us,
    utc_us,
)
from ..validators import rules
from .export import (
    BARS_DIR,
    CHECKPOINT_NAME,
    COMPLETE,
    IN_PROGRESS,
    MANIFEST_NAME,
    PARTIAL,
    parse_local_time,
    require_manifest,
)

TICKS_DIR = "ticks"
PRICE_TYPES = ("last", "bid", "ask")
CHECK_VERSION = "1.0.0"

TICK_COLUMNS = [
    "instrument",
    "contract",
    "price_type",
    "utc_us",
    "price",
    "volume",
    "sequence",
    "source",
    "dataset_id",
    "export_job_id",
]

TICK_ARROW_SCHEMA = pa.schema(
    [
        pa.field("instrument", pa.string(), nullable=False),
        pa.field("contract", pa.string(), nullable=False),
        pa.field("price_type", pa.string(), nullable=False),
        pa.field("utc_us", pa.int64(), nullable=False),
        pa.field("price", pa.float64(), nullable=False),
        pa.field("volume", pa.int64(), nullable=False),
        pa.field("sequence", pa.int64(), nullable=True),
        pa.field("source", pa.string(), nullable=False),
        pa.field("dataset_id", pa.string(), nullable=False),
        pa.field("export_job_id", pa.string(), nullable=False),
    ],
    metadata={
        b"qril_connect_schema": SCHEMA_VERSION.encode(),
        b"time_unit": b"utc_microseconds_since_epoch",
        b"record_kind": b"tick",
    },
)

WRITE_OPTIONS = {
    "compression": "zstd",
    "version": "2.6",
    "write_statistics": False,
    "data_page_version": "2.0",
    "use_dictionary": True,
    "row_group_size": 1_000_000,
}


@dataclass
class Tick:
    instrument: str
    contract: str
    price_type: str
    utc_us: int
    price: float
    volume: int
    sequence: int | None = None
    source: str = "csv"
    dataset_id: str = ""
    export_job_id: str = ""

    def as_row(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in TICK_COLUMNS}


def ticks_from_rows(
    rows: Iterable[dict[str, Any]], tz: str | None, source_kind: str = "csv"
) -> list[Tick]:
    """Turn source rows into ticks. A local ``time`` column requires an explicit zone.

    Consumes the iterable once and keeps only the ticks, so a generator source costs no
    second copy of the raw rows.
    """
    iterator = iter(rows)
    try:
        first = next(iterator)
    except StopIteration:
        raise UsageError("no rows to convert") from None
    has_us = "utc_us" in first
    out: list[Tick] = []
    for row in itertools.chain((first,), iterator):
        stamp = (
            int(row["utc_us"])
            if has_us
            else parse_local_time(row.get("time") or row.get("timestamp"), tz)
        )
        price_type = str(row.get("price_type") or row.get("type") or "last").strip().lower()
        if price_type not in PRICE_TYPES:
            raise UsageError(
                f"unknown price_type {price_type!r} in a tick row: expected last, bid or ask"
            )
        sequence_raw = row.get("sequence")
        sequence = int(sequence_raw) if sequence_raw not in (None, "", "null") else None
        out.append(
            Tick(
                instrument=str(row["instrument"]).strip(),
                contract=str(row["contract"]).strip(),
                price_type=price_type,
                utc_us=stamp,
                price=float(row["price"]),
                volume=int(float(row.get("volume") or 0)),
                sequence=sequence,
                source=row.get("source") or source_kind,
            )
        )
    return out


def tick_partition_path(instrument: str, contract: str, day: dt.date) -> str:
    safe_instrument = instrument.replace(" ", "_").replace("/", "_")
    safe_contract = contract.replace(" ", "_").replace("/", "_")
    return f"{safe_instrument}/{safe_contract}/{day:%Y%m%d}.parquet"


def write_ticks_parquet(path: pathlib.Path, ticks: Iterable[Tick]) -> dict[str, Any]:
    """Write one partition. Sorted by (contract, price_type, utc_us, sequence) — deterministic."""
    ordered = sorted(
        ticks,
        key=lambda t: (
            t.contract,
            t.price_type,
            t.utc_us,
            t.sequence if t.sequence is not None else -1,
        ),
    )
    columns = {name: [tick.as_row()[name] for tick in ordered] for name in TICK_COLUMNS}
    table = pa.table(columns, schema=TICK_ARROW_SCHEMA)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, **WRITE_OPTIONS)
    stamps = table.column("utc_us").to_pylist()
    return {
        "path": path.name,
        "sha256": sha256_file(path),
        "rows": table.num_rows,
        "columns": list(TICK_COLUMNS),
        "min_utc_us": min(stamps) if stamps else None,
        "max_utc_us": max(stamps) if stamps else None,
    }


def read_ticks_dir(directory: pathlib.Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(pathlib.Path(directory).rglob("*.parquet")):
        table = pq.read_table(path)
        rows.extend(table.to_pylist())
    return rows


PARTITION_DATE = re.compile(r"^(\d{8})\.parquet$")


def _partition_day(path: pathlib.Path) -> dt.date | None:
    match = PARTITION_DATE.match(path.name)
    if not match:
        return None
    try:
        return dt.datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def read_ticks_page(
    directory: pathlib.Path,
    *,
    after_us: int | None = None,
    contract: str | None = None,
    limit: int = 1000,
) -> tuple[list[dict[str, Any]], bool]:
    """The next `limit` ticks after `after_us`, in time order, one day at a time.

    Paging has to be cheap on a decade of ticks, so the partitions are grouped by their own day
    first: a day whose window lies completely before `after_us` is skipped from its file name
    without opening it. Only one day is held in memory at once, which is the honest limit of this
    reader — a single day of tens of millions of ticks is more than a paging endpoint should load.

    Returns the rows and whether the caller has to ask again (`has_more`).
    """
    directory = pathlib.Path(directory)
    if not directory.exists():
        return [], False
    by_day: dict[dt.date, list[pathlib.Path]] = {}
    for path in sorted(directory.rglob("*.parquet")):
        day = _partition_day(path)
        if day is None:
            continue  # a file this tool did not write: no day, no order — skip rather than guess
        by_day.setdefault(day, []).append(path)

    out: list[dict[str, Any]] = []
    for day in sorted(by_day):
        start_us = utc_us(dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.timezone.utc))
        day_end_us = start_us + US_PER_DAY
        if after_us is not None and day_end_us <= after_us:
            continue
        rows: list[dict[str, Any]] = []
        for path in by_day[day]:
            rows.extend(pq.read_table(path).to_pylist())
        rows = [
            row
            for row in rows
            if (after_us is None or row["utc_us"] > after_us)
            and (contract is None or row["contract"] == contract)
        ]
        rows.sort(key=lambda r: (r["utc_us"], r["contract"], r["price_type"]))
        for row in rows:
            if len(out) >= limit:
                return out, True
            out.append(row)
        if after_us is None:
            after_us = rows[-1]["utc_us"] if rows else after_us
    return out, False


def _stable_id(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def export_ticks(
    rows: Iterable[dict[str, Any]],
    out: pathlib.Path,
    *,
    source: pathlib.Path,
    tz: str | None = None,
    calendar: Calendar | None = None,
    start: str | None = None,
    end: str | None = None,
    resume: bool = False,
    on_partition: Callable[[str], None] | None = None,
    before_partition: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Write a partitioned tick dataset and its manifest. Same invariants as the bar export."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)

    ticks = ticks_from_rows(rows, tz)
    instruments = sorted({tick.instrument for tick in ticks})
    if len(instruments) > 1:
        raise UsageError(f"source mixes instruments {instruments}: export one instrument per run")
    contracts = sorted({tick.contract for tick in ticks})
    zone = tz or "UTC"
    source_hash = sha256_file(pathlib.Path(source))
    dataset_id = (
        f"{instruments[0].lower()}-ticks-{_stable_id(instruments[0], *contracts, source_hash)}"
    )
    job_id = f"job-{_stable_id(dataset_id, SCHEMA_VERSION)}"
    for tick in ticks:
        tick.dataset_id = dataset_id
        tick.export_job_id = job_id

    manifest = build_manifest(
        export_job_id=job_id,
        dataset_id=dataset_id,
        source={
            "kind": "csv:ticks",
            "path": str(source),
            "nt8_version": None,
            "provider": None,
            "timezone": tz,
            "partition_zone": zone,
            "source_hash": source_hash,
            "source_files": 1,
        },
        timestamp_semantics="event",
        files=[],
        counts={
            "source_rows": len(ticks),
            "exported_rows": 0,
            "rejected_rows": 0,
            "duplicate_rows": 0,
        },
        coverage={"status": "UNKNOWN", "calendar": calendar.name if calendar else None},
        quality_report=None,
        requested_period={"start": start, "end": end} if start and end else None,
    )
    manifest["record_kind"] = "tick"
    manifest["export_status"] = IN_PROGRESS
    manifest["request"] = {"timezone": tz, "partition_zone": zone, "resume": resume}
    if calendar is not None:
        (out / "calendar.json").write_text(
            json.dumps(calendar.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
    write_manifest(out, manifest)
    require_manifest(out)

    checkpoint: dict[str, Any] = {"partitions": {}}
    sketch = out / CHECKPOINT_NAME
    if resume and sketch.exists():
        checkpoint = json.loads(sketch.read_text(encoding="utf-8"))
    done: dict[str, Any] = dict(checkpoint.get("partitions", {}))
    files: list[dict[str, Any]] = []

    groups: dict[tuple[str, str, dt.date], list[Tick]] = defaultdict(list)
    for tick in ticks:
        groups[(tick.instrument, tick.contract, day_in_tz(tick.utc_us, zone))].append(tick)

    try:
        for (part_instrument, part_contract, day), subset in sorted(
            groups.items(), key=lambda item: (item[0][1], item[0][2])
        ):
            if before_partition is not None:
                before_partition()
            rel = tick_partition_path(part_instrument, part_contract, day)
            target = out / TICKS_DIR / rel
            if (
                resume
                and rel in done
                and target.exists()
                and sha256_file(target) == done[rel].get("sha256")
            ):
                files.append(dict(done[rel], skipped=True))
                continue
            facts = write_ticks_parquet(target, subset)
            facts.update(
                {
                    "path": rel,
                    "instrument": part_instrument,
                    "contract": part_contract,
                    "day": day.isoformat(),
                    "format": "parquet",
                }
            )
            files.append(facts)
            done[rel] = {
                key: facts[key] for key in ("path", "sha256", "rows", "min_utc_us", "max_utc_us")
            }
            done[rel].update(
                {"instrument": part_instrument, "contract": part_contract, "day": day.isoformat()}
            )
            checkpoint["partitions"] = done
            if len(done) % 25 == 0:
                sketch.write_text(
                    json.dumps(checkpoint, indent=2, sort_keys=True), encoding="utf-8"
                )
            if on_partition is not None:
                on_partition(rel)
    except BaseException as exc:
        sketch.write_text(json.dumps(checkpoint, indent=2, sort_keys=True), encoding="utf-8")
        manifest["export_status"] = PARTIAL
        manifest["files"] = files
        manifest["counts"]["exported_rows"] = sum(entry["rows"] for entry in files)
        manifest["interrupted_by"] = f"{type(exc).__name__}: {exc}"
        write_manifest(out, manifest)
        raise

    sketch.write_text(json.dumps(checkpoint, indent=2, sort_keys=True), encoding="utf-8")
    report = validate_ticks(
        out, calendar=calendar, tz=zone, ticks=[tick.as_row() for tick in ticks]
    )
    (out / "quality_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    manifest["files"] = files
    manifest["counts"]["exported_rows"] = sum(entry["rows"] for entry in files)
    manifest["counts"]["partitions"] = len(done)
    manifest["export_status"] = COMPLETE
    manifest["coverage"] = {
        "status": report["summary"]["status"],
        "cells_total": report["summary"]["cells_total"],
        "cells_pass": report["summary"]["cells_pass"],
        "cells_fail": report["summary"]["cells_fail"],
        "cells_unknown": report["summary"]["cells_unknown"],
        "calendar": calendar.name if calendar else None,
    }
    manifest["quality_report"] = "quality_report.json"
    write_manifest(out, manifest)
    return manifest


def _finding(code: str, severity: str, detail: str, **kw: Any) -> Finding:
    """Registered codes only — see `rules.py`. Severity is per site, not per code."""
    rules.describe(code)
    if severity not in (ERROR, WARN, INFO):
        raise ValueError(f"finding {code!r} has an unknown severity {severity!r}")
    return Finding(code=code, severity=severity, detail=detail, **kw)


def validate_ticks(
    dataset_dir: pathlib.Path,
    *,
    calendar: Calendar | None = None,
    tz: str = "UTC",
    ticks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Judge a tick dataset: duplicates, ordering, values, and day presence.

    `Cell.timeframe` carries the price type (last/bid/ask) for tick cells; that is the
    dimension a tick coverage matrix is judged along.
    """
    dataset_dir = pathlib.Path(dataset_dir)
    manifest: dict[str, Any] = {}
    if (dataset_dir / MANIFEST_NAME).exists():
        manifest = json.loads((dataset_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    if calendar is None and (dataset_dir / "calendar.json").exists():
        calendar = Calendar.from_dict(
            json.loads((dataset_dir / "calendar.json").read_text(encoding="utf-8"))
        )
        tz = calendar.timezone
    if ticks is None:
        ticks = read_ticks_dir(dataset_dir / TICKS_DIR)

    findings: list[Finding] = []
    cells: list[Cell] = []
    if not ticks:
        findings.append(
            _finding("MISSING_DAY", ERROR, "dataset contains no ticks", evidence=str(dataset_dir))
        )
    if calendar is None:
        findings.append(
            _finding(
                "CALENDAR_MISSING",
                INFO,
                "no session calendar supplied: completeness cannot be judged, so every day is UNKNOWN for coverage",
                evidence="pass --calendar <file> or place calendar.json in the dataset",
            )
        )

    by_series: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for tick in ticks:
        by_series[(tick["instrument"], tick["contract"], tick["price_type"])].append(tick)

    for (instrument, contract, price_type), series in sorted(by_series.items()):
        findings.extend(_check_series(series, instrument, contract, price_type, tz))
        cells.extend(_coverage(series, instrument, contract, price_type, calendar, tz, findings))

    error_days = {(f.contract, f.day) for f in findings if f.severity == ERROR and f.day}
    for cell in cells:
        if (cell.contract, cell.day) in error_days and cell.status != FAIL:
            cell.status = FAIL
            cell.reason = cell.reason or "record-level finding on this day"

    pass_n = sum(1 for c in cells if c.status == PASS)
    fail_n = sum(1 for c in cells if c.status == FAIL)
    unknown_n = sum(1 for c in cells if c.status == UNKNOWN)
    errors = sum(1 for f in findings if f.severity == ERROR)
    if errors or fail_n:
        status = FAIL
    elif unknown_n or any(f.code in ("COVERAGE_UNKNOWN", "CALENDAR_MISSING") for f in findings):
        status = UNKNOWN
    else:
        status = PASS

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": manifest.get("dataset_id", dataset_dir.name),
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "ruleset_version": RULESET_VERSION,
        "record_kind": "tick",
        "calendar": {
            "provided": calendar is not None,
            "name": calendar.name if calendar else None,
            "timezone": calendar.timezone if calendar else None,
        },
        "summary": {
            "status": status,
            "ticks_total": len(ticks),
            "cells_total": len(cells),
            "cells_pass": pass_n,
            "cells_fail": fail_n,
            "cells_unknown": unknown_n,
            "findings_total": len(findings),
        },
        "cells": [c.as_dict() for c in cells],
        "findings": [f.as_dict() for f in findings],
        "checks": [
            {"name": "duplicate_identity", "version": CHECK_VERSION, "ran": True},
            {"name": "monotonic_time", "version": CHECK_VERSION, "ran": True},
            {"name": "price_volume_values", "version": CHECK_VERSION, "ran": True},
            {"name": "day_presence", "version": CHECK_VERSION, "ran": calendar is not None},
        ],
        "tz": tz,
    }


def _check_series(
    series: list[dict[str, Any]], instrument: str, contract: str, price_type: str, tz: str
) -> list[Finding]:
    out: list[Finding] = []
    # Identity and sequence are judged per day: a source may restart its sequence numbering
    # with the session, and calling that a duplicate would be a false positive.
    seen_exact: dict[tuple[str, int, float, int], int] = {}
    seen_sequence: dict[tuple[str, int], int] = {}
    duplicates: dict[str, list[int]] = defaultdict(list)
    sequence_duplicates: dict[str, list[int]] = defaultdict(list)
    previous: int | None = None

    for tick in sorted(
        series, key=lambda t: (t["utc_us"], t["sequence"] if t["sequence"] is not None else -1)
    ):
        stamp = int(tick["utc_us"])
        day = day_in_tz(stamp, tz).isoformat()
        identity = (day, stamp, float(tick["price"]), int(tick["volume"]))
        if identity in seen_exact:
            duplicates[day].append(stamp)
            continue
        seen_exact[identity] = 1
        if tick["sequence"] is not None:
            seq = int(tick["sequence"])
            if (day, seq) in seen_sequence:
                sequence_duplicates[day].append(seq)
                continue
            seen_sequence[(day, seq)] = 1
        if previous is not None and stamp < previous:
            out.append(
                _finding(
                    "NON_MONOTONIC_TIME",
                    ERROR,
                    f"{price_type} ticks go backwards",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                    evidence=f"previous={previous} current={stamp}",
                )
            )
        previous = stamp
        if tick["price"] is None or float(tick["price"]) <= 0:
            out.append(
                _finding(
                    "INVALID_PRICE",
                    ERROR,
                    f"price={tick['price']!r} is not a positive price",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                )
            )
        if tick["volume"] is None or int(tick["volume"]) < 0:
            out.append(
                _finding(
                    "NEGATIVE_VOLUME",
                    ERROR,
                    f"volume={tick['volume']!r}",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                )
            )
        if price_type != "last" and int(tick["volume"] or 0) != 0:
            out.append(
                _finding(
                    "QUOTE_WITH_VOLUME",
                    WARN,
                    f"{price_type} tick carries volume={tick['volume']}; quotes have no volume",
                    instrument=instrument,
                    contract=contract,
                    day=day,
                    utc_us=stamp,
                )
            )

    for day, stamps in sorted(duplicates.items()):
        out.append(
            _finding(
                "DUPLICATE_TICK",
                ERROR,
                f"{price_type}: {len(stamps)} repeated ticks (same time, price and volume) "
                f"({from_utc_us(min(stamps)).isoformat()} .. {from_utc_us(max(stamps)).isoformat()})",
                instrument=instrument,
                contract=contract,
                day=day,
                utc_us=min(stamps),
                evidence=f"contract={contract} price_type={price_type} repeated={len(stamps)}",
            )
        )
    for day, sequences in sorted(sequence_duplicates.items()):
        out.append(
            _finding(
                "DUPLICATE_SEQUENCE",
                ERROR,
                f"{price_type}: {len(sequences)} repeated sequence numbers — the source delivered the same tick twice",
                instrument=instrument,
                contract=contract,
                day=day,
                evidence=f"first_duplicate_sequence={min(sequences)}",
            )
        )
    return out


def _coverage(
    series: list[dict[str, Any]],
    instrument: str,
    contract: str,
    price_type: str,
    calendar: Calendar | None,
    tz: str,
    findings: list[Finding],
) -> list[Cell]:
    """One cell per session, keyed by the local day the session opens on.

    Same rule as the bar validator: an ETH session that opens at 17:00 owns the ticks up to
    16:00 the next day, so tick coverage cannot be keyed by the tick's own calendar day.
    """
    cells: list[Cell] = []
    by_day: dict[dt.date, list[dict[str, Any]]] = defaultdict(list)
    for tick in series:
        by_day[day_in_tz(int(tick["utc_us"]), tz)].append(tick)

    if calendar is None:
        for day in sorted(by_day):
            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="unknown",
                    status=PASS,
                    rows=len(by_day[day]),
                    timeframe=price_type,
                    reason="presence only: no calendar, completeness unknown",
                )
            )
        if by_day:
            findings.append(
                _finding(
                    "COVERAGE_UNKNOWN",
                    WARN,
                    f"{contract} {price_type}: {len(by_day)} days present, completeness not judged (no calendar)",
                    instrument=instrument,
                    contract=contract,
                    evidence="supply a session calendar to grade coverage",
                )
            )
        return cells

    sessions: dict[tuple[dt.date, int], list[int]] = defaultdict(list)
    outside: dict[dt.date, list[int]] = defaultdict(list)
    for tick in series:
        stamp = int(tick["utc_us"])
        found = calendar.session_for(stamp)
        if found is None:
            outside[day_in_tz(stamp, tz)].append(stamp)
        else:
            sessions[(found[0], found[1])].append(stamp)

    first, last = min(by_day) - dt.timedelta(days=1), max(by_day)
    if sessions:
        first = min(first, min(day for day, _ in sessions))
        last = max(last, max(day for day, _ in sessions))

    day = first
    while day <= last:
        sessions_today = calendar.sessions_for(day)
        holiday = calendar.holidays.get(day)
        if not sessions_today:
            stamps = outside.get(day, [])
            if holiday is not None and holiday.kind == "closed" and not stamps:
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="optional",
                        status=PASS,
                        rows=0,
                        timeframe=price_type,
                        reason="market closed per calendar — not a data gap",
                    )
                )
            elif stamps:
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="optional",
                        status=UNKNOWN,
                        rows=len(stamps),
                        timeframe=price_type,
                        reason="ticks on a day the calendar marks closed",
                    )
                )
                findings.append(
                    _finding(
                        "UNEXPECTED_DAY",
                        WARN,
                        f"{contract} {price_type}: ticks on a day the calendar marks closed",
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        evidence=f"calendar={calendar.name}",
                    )
                )
            day += dt.timedelta(days=1)
            continue

        if holiday is not None and holiday.kind != "closed" and not holiday.segments:
            rows = sum(len(v) for (session_day, _), v in sessions.items() if session_day == day)
            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="optional",
                    status=UNKNOWN,
                    rows=rows,
                    timeframe=price_type,
                    reason=(
                        f"calendar marks this day as {holiday.kind} but carries no segment "
                        "override: the expected session is unknown"
                    ),
                )
            )
            day += dt.timedelta(days=1)
            continue

        for start_us, end_us in sessions_today:
            stamps = sessions.get((day, start_us), [])
            if not stamps:
                cells.append(
                    Cell(
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        expected="required",
                        status=FAIL,
                        rows=0,
                        timeframe=price_type,
                        reason="calendar expects a session, no ticks present",
                    )
                )
                findings.append(
                    _finding(
                        "MISSING_DAY",
                        ERROR,
                        f"{contract} {price_type}: no ticks for a session the calendar expects",
                        instrument=instrument,
                        contract=contract,
                        day=day.isoformat(),
                        evidence=(
                            f"calendar={calendar.name} expects "
                            f"{from_utc_us(start_us).isoformat()} .. {from_utc_us(end_us).isoformat()}"
                        ),
                    )
                )
                continue
            cells.append(
                Cell(
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    expected="required",
                    status=PASS,
                    rows=len(stamps),
                    timeframe=price_type,
                    reason=None,
                )
            )

        strays = outside.get(day, [])
        if strays:
            findings.append(
                _finding(
                    "OUTSIDE_SESSION",
                    WARN,
                    f"{contract} {price_type} {day.isoformat()}: {len(strays)} ticks outside every calendar session",
                    instrument=instrument,
                    contract=contract,
                    day=day.isoformat(),
                    utc_us=min(strays),
                    evidence=f"calendar={calendar.name}",
                )
            )
        day += dt.timedelta(days=1)
    return cells


__all__ = [
    "BARS_DIR",
    "PRICE_TYPES",
    "TICKS_DIR",
    "TICK_COLUMNS",
    "Tick",
    "export_ticks",
    "read_ticks_dir",
    "tick_partition_path",
    "ticks_from_rows",
    "validate_ticks",
    "write_ticks_parquet",
]
