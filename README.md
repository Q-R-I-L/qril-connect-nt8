# QRIL Connect for NinjaTrader 8

<p align="center">
  <img src="docs/images/banner.svg" alt="QRIL Connect for NinjaTrader 8" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Q-R-I-L/qril-connect-nt8/actions/workflows/ci.yml"><img alt="ci" src="https://github.com/Q-R-I-L/qril-connect-nt8/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <a href="packages/sdk-python/pyproject.toml"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB.svg"></a>
  <a href="COMPATIBILITY.md"><img alt="NinjaTrader 8" src="https://img.shields.io/badge/NinjaTrader-8-0ea5e9.svg"></a>
</p>

**An auditable bridge from NinjaTrader 8 to research tooling.**
Export futures history, prove what is missing, and know exactly which days you cannot trade on.

```console
$ qrconnect validate mnq/
status    FAIL
cells     90 total, 87 pass, 3 fail, 0 unknown
findings  3
```

**Status: `0.1.0`, first tagged release — still pre-release: not announced, not supported, not ready for users.**
The Python data core works and is tested; the NinjaTrader add-on and the desktop app ship with 0.2.

## What it looks like

<p align="center">
  <img src="docs/images/app-dashboard.png" alt="QRIL Connect desktop app — dataset overview" width="900">
</p>

<p align="center"><sub>The desktop app (0.2 preview) against a generated demo dataset — synthetic fixtures,
no market data. Every number in it comes from the manifest of the dataset it points at.</sub></p>

## The problem this solves

You export futures history out of NinjaTrader, load it in Python, run a backtest — and then
discover the dataset was missing a week, contained 25 duplicated minutes, and had one session
stamped an hour off after a DST change. Existing export tooling hands you a file and no verdict.
This one hands you the file, a checksum, and a report that says exactly which days you cannot trust.

```console
$ qrconnect demo --out demo
$ qrconnect validate demo/with_calendar
dataset   mnq-7ea4f184832e
ruleset   1.0.0
calendar  DEMO RTH 09:30-16:00 ET (synthetic)
status    FAIL
cells     90 total, 87 pass, 3 fail, 0 unknown
findings  3

code                 sev    contract   day         detail
DUPLICATE_RECORD     error  MNQ 03-27  2026-10-06  25 duplicated rows across 25 timestamps …
MISSING_DAY          error  MNQ 12-26  2026-09-17  no bars for a day the calendar expects a session
TIME_SHIFT_DST       error  MNQ 12-26  2026-11-02  first bar 60 min off the expected session start …
```

Exit code 2. `demo/clean` exits 0 with `PASS`; `demo/no_calendar` reports the same defects but
coverage `UNKNOWN` — without a session calendar, completeness is not knowable and this tool does
not guess. The three defects are generated deliberately, and a test asserts that the validator
finds exactly those three and no others.

## What works today

| Command | What it does |
|---|---|
| `qrconnect demo --out DIR` | three synthetic datasets: 60 days, 2 contracts, 3 deliberate defects |
| `qrconnect export --csv SRC --out DIR --tz ZONE` | partitioned Parquet/CSV + manifest + quality report |
| `qrconnect export --kind tick --csv SRC --out DIR` | the same for ticks: `last`/`bid`/`ask` with price and volume |
| `qrconnect validate DIR [--calendar FILE]` | coverage matrix, gaps, duplicates, DST, OHLC and volume checks |
| `qrconnect verify DIR --reference NT8.csv` | compare against an independent NinjaTrader export |
| `qrconnect continuous DIR --out DIR2 --rule volume\|calendar` | derived continuous series, never back-adjusted |
| `qrconnect manifest DIR` | recompute every SHA-256 recorded in the manifest |
| `qrconnect serve DIR` | read-only API on loopback (`/v1/health`, `/v1/datasets`, `/v1/quality/{name}`, OpenAPI 3.1) |
| `qrconnect mock` | the same API over synthetic data, for client development |
| `qrconnect mcp DIR` | read-only MCP server over stdio — four tools, no path arguments, no writes |
| `qrconnect doctor` | what this installation can and cannot do |

The intended 0.1 workflow, since the add-on is not here yet:

```bash
# In NinjaTrader 8: Tools → Historical Data Manager → Export (CSV), for the period you need
qrconnect export --csv MNQ_12-26.csv --out mnq/ --tz America/New_York \
  --calendar calendar.json --start 2026-09-01 --end 2026-10-31
qrconnect verify mnq/ --reference MNQ_12-26.csv --tz America/New_York
```

## What 0.1.0 deliberately does not include

In the open, because this list is the reason the release is believable — and it is also the roadmap.

- **No NinjaTrader add-on**, no DLL, no NinjaScript source. Release 0.2.
- **No `.ncd` reader.** The `db\minute`/`db\tick` format is not officially specified; a reader
  built on a reverse-engineered layout breaks silently on the next NT8 build and decodes data
  with unclear redistribution rights. See `KNOWN_LIMITATIONS.md`.
- **No order entry, no broker login, no accounts.** Not before 0.3, SIM-only, separate review.
- **No live tick stream.** Permanently out of scope (master plan §24.4).
- **No cloud, no registration, no telemetry.** No network call of any kind.
- **No bundled market data** — synthetic fixtures and a generator only.
- **No GUI in 0.1.** CLI, HTTP and MCP. The desktop app (`apps/control-center`, WPF) lives on
  `integration/0.2` — the screenshot above is that branch against a demo dataset.

## Why you can believe the report

Every claim below is a test in this repository, not a sentence in a README:

| Guarantee | Test |
|---|---|
| Two exports of one input are byte-identical | `tests/test_export.py::test_two_runs_are_bit_identical` |
| The manifest exists before the first data file | `tests/test_export.py::test_manifest_exists_before_the_first_parquet_file` |
| An interrupted export is `PARTIAL`, never "successful" | `tests/test_export.py::test_aborted_export_is_partial_and_says_so` |
| No calendar ⇒ coverage `UNKNOWN`, never `PASS` | `tests/test_demo.py::test_demo_without_calendar_is_unknown_not_pass` |
| The demo's three defects are found, and only those | `tests/test_demo.py::test_demo_with_calendar_reports_exactly_three_defects` |
| Market closures are not gaps | `tests/test_demo.py::test_holiday_is_not_a_gap` |
| The API refuses a non-loopback bind | `tests/test_api.py::test_refuses_a_non_loopback_bind` |
| The MCP server refuses path traversal | `tests/test_mcp.py::test_path_traversal_is_refused` |
| A derived series leaves its source untouched | `tests/test_continuous.py::test_not_back_adjusted_and_source_untouched` |
| Exit codes are what the documentation says | `tests/test_cli.py` |

CI runs the suite on Linux, macOS and Windows, enforces `mypy --strict` and ≥ 85 % coverage on
the data core, scans for secrets and data artefacts, and asserts that two runs of the demo
produce identical partition checksums.

## Install

Not on PyPI yet — publishing a public package is a separate decision that has not
been taken. Until then the supported path is from source:

```bash
git clone https://github.com/Q-R-I-L/qril-connect-nt8
pip install -e "packages/sdk-python"     # Python 3.10+; pyarrow is the only runtime dependency
qrconnect doctor
```

From a checkout, for development:

```bash
pip install -e "packages/sdk-python[dev]"
python -m pytest packages/sdk-python
python benchmarks/benchmark.py --rows 500000
```

## What a dataset looks like

```
dataset/bars/<instrument>/<contract>/<YYYYMMDD>.parquet      bars: OHLCV
dataset/ticks/<instrument>/<contract>/<YYYYMMDD>.parquet     ticks: price_type, price, volume, sequence
dataset/manifest.json        SHA-256 per file, counts, source, timestamp semantics, requested period
dataset/checkpoint.json      resumable progress (`--resume`)
dataset/quality_report.json  cells, findings, evidence
```

Seven versioned JSON Schemas, plus the rules a schema cannot express (OHLC bounds, duplicate
identity, session alignment, DST shifts), live in `packages/data-contracts/`. Every timestamp is
UTC microseconds since the epoch; local time exists only at the edges and always carries an
explicit IANA zone.

## For agents and other programs

- `llms.txt` — the machine-readable map of this repository.
- `skills/` — three agent skills: export, validate, move a dataset. Installable with the
  [`skills`](https://www.npmjs.com/package/skills) CLI:

  ```bash
  npx skills add ./path/to/this/checkout      # verified 2026-11-06: "Installed 3 skills"
  npx skills add Q-R-I-L/qril-connect-nt8     # works once the repository is public
  ```
- `qrconnect mcp <root>` — read-only MCP over stdio: `list_datasets`, `get_quality`,
  `get_manifest`, `read_bars`.
- `qrconnect serve <root>` — read-only HTTP with an OpenAPI 3.1 description.

There is no write endpoint and no order endpoint anywhere in this package.

## Performance

Half a million 1-minute bars: export 30.0 s, validate 31.5 s, 11.2 MB Parquet from 34 MB CSV, on
the machine named in `BENCHMARK.md`. That file also says what the number does not cover.

## Layout

```
apps/nt8-addon/            NinjaTrader 8 add-on (net48, Windows only) — 0.2
apps/local-agent/          Local agent: this Python package, bundled as one executable
apps/control-center/       Desktop app (WPF, Windows) — integration/0.2
packages/data-contracts/   Versioned schemas, shared by all components
packages/sdk-python/       Python core, SDK and CLI (`qril-connect`, `qrconnect`)
skills/                    Agent skills for this tool
benchmarks/                The reproducible benchmark behind BENCHMARK.md
docs/                      Architecture, audit records, GitHub setup
```

## Building the add-on

The add-on requires .NET SDK 8 and a licensed Windows installation of NinjaTrader 8, and is never
built with a bundled or redistributed NinjaTrader assembly. It is not part of 0.1.0.

## Documentation

| Document | What it answers |
|---|---|
| `ARCHITECTURE.md` | how the core, the add-on and the desktop app fit together |
| `COMPATIBILITY.md` | which NinjaTrader builds, Python versions and platforms are supported |
| `KNOWN_LIMITATIONS.md` | what the tool deliberately cannot prove — and why it says so |
| `PROVENANCE.md` | what was studied, what was written here, and the licence position |
| `BENCHMARK.md` | the numbers, the machine they were measured on, and what they do not cover |
| `SECURITY.md` | how to report a vulnerability, and what is out of scope |
| `docs/RELEASE-PROCESS.md` | what a release is, the preconditions, and what stays manual |

## Contributing

Not open for contributions yet. Issues, discussions and the contribution guide will be enabled
together with the public release; the rules are already written down in `CONTRIBUTING.md` and
`docs/DEVELOPMENT_WORKFLOW.md`.

## Licence

Apache-2.0 (`LICENSE`). `NOTICE` records what the licence does not cover. Code provenance,
including the external projects that were studied and the result of the comparison, is in
`PROVENANCE.md`; names and marks are in `TRADEMARKS.md`. NinjaTrader assemblies and market data are
never distributed here, and a NinjaTrader connection does not by itself permit redistribution of
the data it produces.
