# QRIL Connect for NinjaTrader 8

<p align="center">
  <img src="docs/images/banner.svg" alt="QRIL Connect for NinjaTrader 8" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Q-R-I-L/qril-connect-nt8/actions/workflows/ci.yml"><img alt="ci" src="https://github.com/Q-R-I-L/qril-connect-nt8/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <a href="packages/sdk-python/pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB.svg"></a>
  <a href="COMPATIBILITY.md"><img alt="NinjaTrader 8" src="https://img.shields.io/badge/NinjaTrader-8-0ea5e9.svg"></a>
</p>

**Export NT8 history without losing a week to a broken dataset.**

NinjaTrader hands you a CSV and no verdict. QRIL Connect hands you a partitioned Parquet/CSV
dataset, a SHA-256 manifest and a report that names every day you cannot trust — and says
`UNKNOWN` instead of `PASS` when it cannot know. Free, open source, and it runs next to NT8 without
touching your live feed or your orders.

```console
$ qrconnect export --csv "MNQ 12-26.csv" --out data/MNQ --tz America/New_York
$ qrconnect validate data/MNQ --calendar packages/data-contracts/calendars/cme-equity-index-rth-2026.json
status    PASS
cells     240 total, 240 pass, 0 fail, 0 unknown

$ qrconnect validate data/MNQ          # no calendar: completeness is not knowable
status    UNKNOWN                      # exit code 3 — not PASS, and the reason is on the page
```

**Status: `0.2.1`, third tagged release — pre-release.** The data core, the CLI, the local API, the export queue and
the Windows control centre are built and tested; the NinjaTrader add-on is in this tree and its
live history pull was measured on NT8 8.1.9.3 on 2026-12-16 (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md`).
Order entry is not armed. Nothing here is announced or supported yet.

**Product page: <https://qril.io/connect/>** — what it does, the screenshots, the limitations, and
every capability with the test that proves it.

| Where to start | |
|---|---|
| **I want to try it** | [`docs/QUICKSTART.md`](docs/QUICKSTART.md) — install, demo, export, queue, control centre; every command was run from the built wheel |
| **I want to see the claims** | the product site is generated from `website/claims.json`: a claim without a test or a command that proves it does not build |
| **I want to know what is missing** | [`KNOWN_LIMITATIONS.md`](KNOWN_LIMITATIONS.md) — written before the questions, not after |
| **I want to build on it** | `POST /v1/jobs` (export queue), `GET /v1/datasets/{name}/ticks` (paged ticks), `/v1/events` (SSE), OpenAPI 3.1, Python + TypeScript clients |

<p align="center">
  <img src="docs/images/app-dashboard.png" alt="QRIL Connect control centre — dataset overview" width="900">
</p>

<p align="center"><sub>The Windows control centre (0.2 preview) against a generated demo dataset —
synthetic fixtures, no market data. Every number in it comes from the manifest of the dataset it
points at.</sub></p>

### Who this is for

- **Quant researchers** who need NT8 futures history as partitioned Parquet with a checksum, not a
  single 4 GB CSV.
- **Prop desks and small funds** that have to answer "is this dataset complete?" with evidence
  rather than a feeling — usually right before a backtest result is believed.
- **Tooling authors** who want a documented local API over NT8 data instead of scraping files.

### Who this is not for

- **Live charting.** There is no market-data stream in this product, and the quote monitor says
  `STALE` rather than pretending otherwise.
- **Order routing as a feature.** Orders exist only behind a policy file that is fail-closed, dry run
  by default and SIM-only unless the policy says otherwise; the add-on's submit path is not released.
- **Anyone who wants `.ncd` support.** The format is not specified and the rights are unclear, so it
  is deliberately out of scope. `KNOWN_LIMITATIONS.md` says why.

### What makes it different

Four decisions, each with a test:

1. **Determinism is a test, not a promise.** Two exports of the same source are byte-identical
   (`test_integrity.py::test_two_exports_are_byte_identical`), which is what makes a manifest
   checksum mean anything.
2. **`UNKNOWN` is a result.** Without a session calendar, completeness is not knowable — the verdict
   is `UNKNOWN` and the exit code says so. Guessing `PASS` is how a bad dataset reaches a backtest.
3. **No invented value.** A missing commission stays `null`, a missing bid stays absent, a missing
   day is listed with its evidence. No plausible default anywhere.
4. **The demo is a test.** The sample dataset carries three deliberate defects, and a test asserts
   the validator finds exactly those three.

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
| `qrconnect depth --csv SRC [--tz ZONE] [--start D] [--end D]` | what the source holds per contract: rows, days with data, first/last day, rows/day — before an export is started |
| `qrconnect export --csv SRC --out DIR --tz ZONE` | partitioned Parquet/CSV + manifest + quality report |
| `qrconnect export --kind tick --csv SRC --out DIR` | the same for ticks: `last`/`bid`/`ask` with price and volume |
| `qrconnect validate DIR [--calendar FILE] [--html FILE]` | coverage matrix, gaps, duplicates, DST, OHLC and volume checks; `--html` writes one self-contained, fully escaped report page |
| `qrconnect calendar FILE [--start D] [--end D]` | what a trading-hours template claims, day by day: sessions in local time and UTC, holidays, halts, half days |
| `qrconnect verify DIR --reference NT8.csv` | compare against an independent NinjaTrader export |
| `qrconnect addon --pipe qril-connect [--require history,quotes]` | what the add-on is and what it can do: product, versions, protocol, `features`; not connected (1), incompatible (2) or unconfirmed (3) — three different answers |
| `qrconnect history --pipe qril-connect --instrument ES --contract "ES 12-26" --start D --end D [--out DIR]` | pull history from the add-on over the named pipe and export it in one step — sequence, counts and stream hash verified, `truncated` becomes `UNKNOWN` |
| `qrconnect quotes --pipe qril-connect --instrument ES --contract "ES 12-26" [--max-age S]` | one price snapshot with a verdict (`FRESH`/`STALE`/`UNKNOWN` as exit codes 0/2/3) — a snapshot, not a stream, and bid/ask stay absent if the add-on does not report them |
| `qrconnect roll-plan DIR [--rule volume\|calendar]` | which contract is active when, the roll day and its evidence — writes nothing |
| `qrconnect continuous DIR --out DIR2 --rule volume\|calendar` | derived continuous series, never back-adjusted |
| `qrconnect rollover --dataset DIR [--max-gap-points N]` | the seams of a continuous series: declared rolls checked against the files, volumes on both sides, unadjusted gap |
| `qrconnect executions --csv SRC --out DIR [--tz ZONE]` | import fills, collapse duplicates, write native records to `executions/` and FIFO round-trips to `trades/` (one dataset, two trees) |
| `qrconnect positions --csv SRC --out DIR [--tz ZONE]` | import a broker position snapshot: what was open, at which moment, per account — sign/flag conflicts and refused rows are reported, never repaired |
| `qrconnect accounts --csv SRC --out DIR [--tz ZONE]` | import broker account snapshots: cash, equity, buying power as reported — an unreported measure stays absent, an empty one stays `null` |
| `qrconnect reconcile --dataset DIR --statement CSV [--key COLS] [--report FILE]` | compare the fills with the broker's statement: matched, differing, missing on either side — a report, never a repair |
| `qrconnect jobs submit --csv SRC --out DIR --tz ZONE [--kind tick]` | validate the request and put it in the queue; nothing is exported yet |
| `qrconnect jobs list \| show ID \| run [--max N] \| resume ID \| cancel ID \| recover` | the queue: survives the process, resumes by checksum, stops between partitions |
| `qrconnect manifest DIR` | recompute every SHA-256 recorded in the manifest |
| `qrconnect agent [--root DIR] [--port N] [--no-browser]` | the same server as `serve`, but started the way a shortcut starts it: roots from the configuration (`dataset_root`, else `<state>/datasets`), one single-use pairing URL opened in the browser, and the server stopped when it exits |
| `qrconnect serve DIR [--state JOBS]` | local API on loopback, **bearer token required**, `/v1/health`, `/v1/datasets`, `/v1/quality/{name}`, `/v1/jobs`, `/v1/jobs/{id}/cancel|resume`, `/v1/sources`, `/v1/datasets/{name}/manifest`, `/v1/datasets/{name}/ticks` (paged by `after`), `/v1/events` (server-sent events for job changes), OpenAPI 3.1. Runs the export queue in-process (`--no-worker` switches that off); prints a single-use link to the local control centre (`/ui`) |
| `qrconnect mock` | the same API over synthetic data, for client development (token included) |
| `qrconnect mcp DIR` | read-only MCP server over stdio — four tools, no path arguments, no writes |
| `qrconnect doctor` | what this installation can and cannot do |
| `qrconnect logs [--tail N] [--level L] [--event NAME] [--json]` | the event log: redacted when the line is written, rotated by size, a damaged line counted not fatal |
| `qrconnect resources [--root DIR] [--state DIR] [--json]` | measured consumption: memory now and peak, CPU, threads, handles, a bounded disk walk, export counts |
| `qrconnect config [--config FILE] [--json]` | validate the configuration file and print every effective value with its source; exit `1` on a problem |
| `qrconnect guard show \| write [--policy FILE] [--account ID] [--enable] [--no-dry-run]` | the order policy: print the guard's verdict and limits, or write the one file that arms the order path (fail-closed, dry run by default, mode 0600) |
| `qrconnect support-bundle --out FILE [--root DIR] [--state DIR]` | one ZIP for a bug report: doctor output, dataset/job metadata, **redacted** paths and token, no data rows |
| `qrconnect release-bundle --out DIR [--wheel W] [--commit SHA]` | the download: wheel, per-user install/uninstall scripts, NinjaScript sources, `SHA256SUMS`, manifest — reproducible |
| `qrconnect pair status \| adopt --endpoint https://api.qril.io --account ID --token-file FILE \| revoke` | the optional QRIL connection for registered qril.io members: off by default, scoped, expiring, revocable offline; the exchange itself is not implemented |
| `qrconnect qril-prepare --dataset DIR --out DIR [--include-data]` | stage one dataset for a QRIL DataVault import: identity, checksums, manifest excerpt — nothing is sent |
| `qrconnect site --out DIR [--check]` | build the public site from `website/claims.json`; a shipped claim without a test or a run behind it stops the build |
| `qrconnect types [--check] [--root DIR]` | regenerate the Python and TypeScript bindings from the JSON Schemas; `--check` exits 1 when either is stale (CI gate) |

The intended 0.1 workflow, since the add-on is not here yet:

```bash
# In NinjaTrader 8: Tools → Historical Data Manager → Export (CSV), for the period you need
qrconnect export --csv MNQ_12-26.csv --out mnq/ --tz America/New_York \
  --calendar calendar.json --start 2026-09-01 --end 2026-10-31
qrconnect verify mnq/ --reference MNQ_12-26.csv --tz America/New_York
```

## What this release deliberately does not include

In the open, because this list is the reason the release is believable — and it is also the roadmap.

- **No add-on DLL in the wheel.** The add-on is a NinjaScript project under `apps/nt8-addon`; it
  compiles only against a licensed NinjaTrader 8 installation and is built on a Windows machine by
  the procedure in `COMPATIBILITY.md`. The wheel carries the core library and the CLI.
- **No `.ncd` reader.** The `db\minute`/`db\tick` format is not officially specified; a reader
  built on a reverse-engineered layout breaks silently on the next NT8 build and decodes data
  with unclear redistribution rights. See `KNOWN_LIMITATIONS.md`.
- **No order submission.** The order path exists in the core (pipe, guards, ledger) but the gate is
  closed (`armed=0`), no broker login, no account is touched, and nothing in the wheel can send an
  order. Live order entry needs a security review that does not exist yet.
- **No live tick stream.** Permanently out of scope (master plan §24.4).
- **No cloud, no registration, no telemetry.** No network call of any kind.
- **No bundled market data** — synthetic fixtures and a generator only.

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
| Every API path answers 401 without a token | `tests/test_api.py::test_every_path_needs_a_token` |
| The token is a file outside the dataset, mode 600 | `tests/test_api.py::test_the_token_is_a_file_outside_the_dataset_with_mode_600` |
| The MCP server refuses path traversal | `tests/test_mcp.py::test_path_traversal_is_refused` |
| A derived series leaves its source untouched | `tests/test_continuous.py::test_not_back_adjusted_and_source_untouched` |
| Exit codes are what the documentation says | `tests/test_cli.py` |

CI runs the suite on Linux, macOS and Windows, enforces `mypy --strict` and ≥ 85 % coverage on
the data core, scans for secrets and data artefacts, and asserts that two runs of the demo
produce identical partition checksums.

## Install

Not on PyPI yet — publishing a public package is a separate decision that has not been taken.
Until then, from a checkout:

```bash
git clone https://github.com/Q-R-I-L/qril-connect-nt8
pip install -e "packages/sdk-python"     # Python 3.10+; pyarrow is the only runtime dependency
qrconnect doctor
```

For development:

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

Thirteen versioned JSON Schemas, plus the rules a schema cannot express (OHLC bounds, duplicate
identity, session alignment, DST shifts), live in `packages/data-contracts/`: bars, ticks,
instruments, contracts, sessions, executions, orders, positions, account snapshots, export jobs,
export manifests, quality reports and the dataset registration. Their typed bindings — Python
(`qril_connect.contracts`) and TypeScript (`packages/sdk-typescript/`) — are **generated** from
those schemas by `qrconnect types`; a schema change without regenerating them fails the build.
Every timestamp is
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
- `qrconnect support-bundle --out report.zip --root mnq/` — when something goes wrong. The bundle
  carries metadata only (no prices), replaces your home directory, dataset paths and API token, and
  refuses to be written if the token still appears on the bytes it is about to write.
- `qrconnect mcp <root>` — read-only MCP over stdio: `list_datasets`, `get_quality`,
  `get_manifest`, `read_bars`.
- `qrconnect agent [--root DIR]` — the double-clickable form of `serve`: it takes the roots from the
  configuration, prints one single-use pairing URL, opens it, and stops the server on exit. The
  launcher (`apps/control-center/launcher.sh` / `launcher.cmd`) and the frozen
  `qril-connect-agent` executable (`apps/local-agent/`) are both this one command.
- `qrconnect serve <root>` — local HTTP with an OpenAPI 3.1 description. It binds to loopback
  **and** requires a bearer token: on a shared machine any local process can reach a loopback port,
  so the bind address alone is not access control. The token is created on first start, mode 600, in
  your user state directory (`~/.local/state/qril-connect/api-token`, override with
  `--token-file PATH` or `$QRCONNECT_TOKEN`) — never inside the dataset, so a dataset can be copied
  or shared without carrying a credential.

  ```bash
  qrconnect serve mnq/ &          # prints the endpoint and, on first run, the token
  curl -H "Authorization: Bearer $(cat ~/.local/state/qril-connect/api-token)" \
       http://127.0.0.1:8765/v1/datasets
  ```

### Fills in, round-trips derived — never the other way round

`qrconnect executions` writes what the broker reported (`executions/<account>/<day>.parquet`) and,
separately, the FIFO round-trips computed from it (`trades/<account>/<day>.parquet`). The manifest
marks each file `native` or `derived`. Nothing overwrites the fills, so a disputed trade can always
be walked back to the executions that produced it.

- An exact repeat of `(account, execution_id)` is collapsed **and counted** (`DUPLICATE_EXECUTION`).
- The same id with different price or size is a conflict: the first record is kept, the dataset is
  `FAIL` (`DUPLICATE_EXECUTION_CONFLICT`). One of the two is wrong and the tool cannot tell which.
- A missing commission stays `null`, `net_pnl` stays `null` and the dataset is `UNKNOWN` — an unknown
  fee is not zero.

There are two write paths, and both need the bearer token in a header — the browse cookie is
refused, so a page cannot queue work or an order on this machine:

- `POST /v1/jobs` queues an export.
- `POST /v1/orders` judges an order against the policy file and only sends it when that policy is
  armed. The guard is fail-closed: no policy file, a malformed one, or `enabled: false` refuses every
  order; `dry_run` judges and sends nothing; `sim_only` refuses accounts that do not prove they are
  a simulation. A market order under a notional limit is refused, because its price is unknown —
  nothing here invents one.

### Snapshots are what the broker said, not what could be computed

`qrconnect positions` and `qrconnect accounts` write what an account surface *reported*, one dataset
each: `positions/<account>/<day>.parquet` and `accounts/<account>/<day>.parquet`, with the same
manifest, checksums and quality report as every other export. They are imports — there is no live
sync yet, and the report says so (`completeness: "unverified"`): whether the file holds *every* open
position can only be judged against the broker, not against the file.

- **A position is never reconstructed here.** Rebuilt state from fills belongs in `trades/`, marked
  derived. Writing a computed average price next to the broker's would create a second truth.
- **A sign that contradicts the reported direction is fatal** (`POSITION_SIGN_CONFLICT`): the schema
  keeps both `quantity` and `market_position` on purpose, so their disagreement is a defect to see.
- **A row missing a required field is refused and counted** (`SNAPSHOT_ROW_REJECTED`), because a
  position that silently vanishes from an export is more dangerous than a failed export.
- **An unreported number is absent, an empty one is `null`, and zero means zero.** A provider that
  does not report buying power must not end up looking like an account with none.
- **A timestamp without a zone is refused**, not read as UTC: `--tz` is required exactly when the
  source does not carry an offset.

### A queue, because a decade of ticks is not one command

`qrconnect jobs` separates deciding from running. `jobs submit` validates the request and writes the
job to a state directory; `jobs run` works through the queue, oldest first. The queue survives the
process:

- **The worker holds an OS file lock** on its job for the job's lifetime, so `kill -9` releases it and
  `jobs recover` can tell an orphaned job from a live one without guessing. A recovered job is
  `INTERRUPTED`, never silently rerun.
- **Cancel is checked before the next partition is written**, so a cancelled export stops between
  partitions and leaves its manifest at `PARTIAL` — it never looks finished.
- **Resume skips the partitions whose checksum still matches** (checkpoint every 25 partitions), so a
  crash costs at most 24 partitions of work. Measured: killed after partition 27 of 30, resume wrote
  exactly the 5 the checkpoint did not cover.
- **A job is `COMPLETE` only when its manifest is.** Two artefacts, one claim.

State lives in `~/.local/state/qril-connect/jobs` (override with `--state` or `$QRCONNECT_JOBS`),
never inside a dataset. There is one worker per state directory, because two workers would write the
same partitions.

## Performance

Half a million 1-minute bars: export 30.0 s, validate 31.5 s, 11.2 MB Parquet from 34 MB CSV, on
the machine named in `BENCHMARK.md`. That file also says what the number does not cover.

## Examples

`examples/` holds five examples that the test suite runs, not five files that look plausible:
[read a dataset with pyarrow](examples/python/read_dataset.py),
[import your own CSV](examples/python/import_own_csv.py),
[talk to the local API from Python](examples/python/api_client.py),
[the same in a notebook](examples/notebooks/quickstart.ipynb), and
[the JavaScript client](examples/typescript/read_ticks.mjs). See
[`examples/README.md`](examples/README.md) for the run commands.

## Layout

```
apps/nt8-addon/            NinjaTrader 8 add-on (net48, Windows only) — 0.2
apps/local-agent/          Local agent: this Python package, bundled as one executable
packages/data-contracts/   Versioned schemas, shared by all components
packages/sdk-python/       Python core, SDK and CLI (`qril-connect`, `qrconnect`)
packages/sdk-typescript/   Generated TypeScript types and a dependency-free client for the API
examples/                  Working examples (pyarrow, importer, API client, notebook, JS client)
skills/                    Agent skills for this tool
benchmarks/                The reproducible benchmark behind BENCHMARK.md
docs/                      Architecture, audit records, GitHub setup
```

## Building the add-on

The add-on requires .NET SDK 8 and a licensed Windows installation of NinjaTrader 8, and is never
built with a bundled or redistributed NinjaTrader assembly. It is not part of 0.1.0.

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
