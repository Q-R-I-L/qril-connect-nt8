# qril-connect — Python core and SDK

The research side of QRIL Connect for NinjaTrader 8: read history, write research-ready Parquet,
and get a quality report that says what you can and cannot prove about the data.

**Status: `0.2.0`, second tagged release — pre-release. Not announced. The NinjaTrader add-on is not a released artefact.**

```bash
pip install -e "packages/sdk-python"   # from a checkout; not on PyPI yet
qrconnect demo --out demo          # synthetic data, no NinjaTrader, no market data
qrconnect validate demo/with_calendar
```

```
dataset   mnq-20261106-0662
ruleset   1.0.0
calendar  DEMO RTH 09:30-16:00 ET (synthetic)
status    FAIL
cells     90 total, 87 pass, 3 fail, 0 unknown
findings  3

code                 sev    contract   day         detail
DUPLICATE_RECORD     error  MNQ 03-27  2026-10-06  25 duplicated rows across 25 timestamps …
MISSING_DAY          error  MNQ 12-26  2026-09-17  no bars for a day the calendar expects a session
TIME_SHIFT_DST       error  MNQ 12-26  2026-11-02  first bar 60 min off … after the DST change
```

`demo/clean` reports `PASS` with zero findings, `demo/no_calendar` reports the same defects but
coverage `UNKNOWN`. The demo contains exactly the three defects above; a test asserts that equality.

## Commands

| Command | What it does |
|---|---|
| `qrconnect demo --out DIR` | three synthetic datasets: `with_calendar`, `no_calendar`, `clean` |
| `qrconnect validate DIR [--html FILE]` | quality report; writes `quality_report.json` into the dataset |
| `qrconnect export --csv FILE --out DIR --tz ZONE` | canonical CSV → partitioned Parquet + manifest + report |
| `qrconnect export --kind tick --csv FILE --out DIR` | ticks (last/bid/ask) → partitioned Parquet, judged separately |
| `qrconnect verify DIR --reference NT8.csv --tz ZONE` | compare against an independent NinjaTrader export |
| `qrconnect continuous DIR --out DIR2 --rule volume\|calendar` | derived continuous series, never back-adjusted |
| `qrconnect manifest DIR` | recompute every recorded checksum |
| `qrconnect serve DIR --port 8765` | local API, loopback only; runs the export queue |
| `qrconnect mock` | that API over synthetic data, for client development |
| `qrconnect mcp DIR` | read-only MCP over stdio — four tools, no paths, no writes |
| `qrconnect doctor` | installation self-check and an honest "what is missing" |

Exit codes are part of the interface: `0` PASS, `1` usage error, `2` FAIL, `3` UNKNOWN.
A pipeline can therefore refuse to publish a dataset without parsing text. Note that `export`
returns the verdict of its own quality report: without `--calendar` that is `3`, because
completeness cannot be judged — not because the export failed.

`export` writes `bars/<instrument>/<contract>/<YYYYMMDD>.parquet`, a manifest **before** the
first data file, a checkpoint for `--resume`, and refuses to write into a directory that has no
manifest. An interrupted run leaves `export_status: PARTIAL` behind.

## What it guarantees

- **Deterministic output.** Two exports of the same input are byte-identical (test).
- **Manifest on every export** with SHA-256 per file and the requested period.
- **`UNKNOWN` is a result.** No calendar → completeness is unknown, never `PASS`.
- **Evidence with every finding** — file, timestamp, expected value.
- **Loopback only.** The API refuses a non-loopback bind (test). Its only write path is the export
  queue (`POST /v1/jobs`), and that one requires the bearer token in a header — the browser cookie
  is refused, so a page cannot queue work on this machine.
- **`PARTIAL` is a status, not a footnote.** An aborted export says so in its manifest and has no
  quality report; `--resume` finishes what the abort left, skipping only partitions whose
  checksum still matches.
- **Continuous means derived.** Roll decisions are recorded, the source dataset's checksums are
  unchanged afterwards, and nothing is back-adjusted.

## What it does not do (yet)

- No NinjaTrader add-on. It follows in 0.2 (see `ROADMAP.md`).
- No `.ncd` reader, and none planned while the format is unspecified and the data rights are
  unclear — use NT8's own CSV export as the input. See `KNOWN_LIMITATIONS.md`.
- No order entry, no broker login, no account handling. Not planned before 0.3, SIM only.
- No live tick stream. Not planned at all.
- No GUI. CLI and API.

## Develop

```bash
pip install -e ".[dev]"
pytest -q                                  # 65 tests
mypy --strict                              # configured in pyproject.toml
pytest --cov=qril_connect --cov-report=term  # gate: 85 %
python ../../benchmarks/benchmark.py --rows 500000
```

Tests need `pyarrow` only. They run on Linux, macOS and Windows — that is why the data core is
Python and not a second implementation in C#.
