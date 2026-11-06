# qril-connect — Python core and SDK

The research side of QRIL Connect for NinjaTrader 8: read history, write research-ready Parquet,
and get a quality report that says what you can and cannot prove about the data.

**Status: pre-release (`0.1.0.dev0`). Not announced. The NinjaTrader add-on is not in this release.**

```bash
pip install qril-connect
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
| `qrconnect export --csv FILE --out DIR --tz ZONE` | canonical CSV → Parquet + manifest + report |
| `qrconnect verify DIR --reference NT8.csv --tz ZONE` | compare against an independent NinjaTrader export |
| `qrconnect manifest DIR` | recompute every recorded checksum |
| `qrconnect serve DIR --port 8765` | read-only local API, loopback only |

Exit codes are part of the interface: `0` PASS, `1` usage error, `2` FAIL, `3` UNKNOWN.
A pipeline can therefore refuse to publish a dataset without parsing text.

## What it guarantees

- **Deterministic output.** Two exports of the same input are byte-identical (test).
- **Manifest on every export** with SHA-256 per file and the requested period.
- **`UNKNOWN` is a result.** No calendar → completeness is unknown, never `PASS`.
- **Evidence with every finding** — file, timestamp, expected value.
- **Loopback only.** The API refuses a non-loopback bind (test), and has no write endpoint at all.

## What it does not do (yet)

- No NinjaTrader add-on, no `.ncd` reader in this release — both follow in 0.2 (see `ROADMAP.md`).
- No order entry, no broker login, no account handling. Not planned before 0.3, SIM only.
- No live tick stream. Not planned at all.
- No GUI. CLI and API.

## Develop

```bash
pip install -e ".[dev]"
pytest -q
```

Tests need `pyarrow` only. They run on Linux, macOS and Windows — that is why the data core is
Python and not a second implementation in C#.
