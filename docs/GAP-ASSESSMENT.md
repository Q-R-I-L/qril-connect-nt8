# OpenBridge / QRIL Connect — Readiness & Gap Assessment

**Plan reference:** QRIL-OB-EMP-001 v1.0, §23 (the mandatory first work package)
**Assessment date:** 2026-11-23 · **Product name:** QRIL Connect · **Repository:** `Q-R-I-L/qril-connect-nt8` (private)
**Assessed by:** measured against the working tree, not against the plan's intentions.

Every claim below is either a file, a command output or a test name. Where something is unknown it
says `UNKNOWN` — the same rule this product applies to market data.

---

## 1. Inventory of the existing NT8 add-on

Measured on the working tree (`apps/`, `packages/`, `tests/selftest`):

| Component | Files | Lines | State |
|---|---:|---:|---|
| `packages/core` (`QrilConnector.Core`) | 11 | 5,739 | builds `netstandard2.0` on Linux, self-tested |
| `apps/nt8-addon` (`QrilConnector.Nt8`) | 4 | 3,499 | `net48`; builds only on a licensed Windows host |
| `tests/selftest` | 4 | 2,361 | **304 checks, all green** (Linux, .NET 8, measured 2026-12-17) |
| `packages/sdk-python` | 45 | — | **720 pytest checks green** (`main`, measured 2026-12-17); coverage gate ≥ 85 % in CI |
| `packages/data-contracts` | 16 | — | 13 versioned JSON schemas + `SCHEMA.md` |

Functional inventory of the C# side (what the code actually does today):

- Protocol v1 over WebSocket with envelope rules, decimal strings, sequence numbers, ack handling.
- Frame spool (disk buffering) with overflow policy, restart survival, precedence rules.
- Tick ingestion with out-of-order tolerance, bid/ask/last classification, no invented bars.
- Bar aggregation with configurable buckets, documented non-guaranteed ordering.
- Instrument and account publishing with throttling; account state-change publish (WP-02b).
- Counter/diagnostic block with a frame-size cap (WP-02b).
- Order submission path: single OCO bracket, `client_order_id`, fail-closed grant, `OrderGuard`
  (risk limits, account allowlist, kill switch, idempotency, bracket side check, audit trail).
- **No** history request path (`BarsRequest`/`Bars` export) exists in the extracted code.
- **No** execution/trade export path exists; `Account.Executions` is read via reflection only.

## 2. Reusability of what exists

| Component | Reuse for the product | Reasoning |
|---|---|---|
| `Protocol` / `Frame` / decimal encoding | **as is** | independent of QRIL; frame cap now enforced and tested |
| `FrameSpool` | **as is** | a disk buffer is exactly what a resumable export needs |
| `BarAggregator` | **as is** | no invented bars; ordering caveat documented |
| `Integritaet` | **as is** | counters become the agent's diagnostic surface |
| `Nt8HostAdapter` | **with rework** | hosts QRIL-specific wiring, `C:\qril\…` paths, German comments; the history path is missing entirely |
| `ConnectorClient` | **partly** | WebSocket client for the QRIL server; the product needs a **named pipe** to a local agent instead |
| `OrderGuard` | **as is, merged** | closes S1–S6; the policy source (`qrconnect guard`) and the dry run exist since the merge to `main` (`13c8830`), still fail-closed and not armed |
| NT8 add-on bootstrap (`AddOn.cs`) | **with rework** | 1,000-line config/menu/file handling tied to `C:\qril\connector.json` |
| Python core + schemas + tests | **as is** | this already is the 0.1 product |

Judgement: the reusable part is the **protocol discipline and the write-side quality**, not the
architecture. The product's architecture (named pipe, local agent, no server) does not exist in the
extracted code — it is a port, not a refactor.

## 3. Masterplan conformance (modules OB-01 … OB-11)

`done` = shipped and tested · `partial` = part of it exists · `none` = no code · `out` = deliberately
out of scope

| Module | State | What exists | What is missing |
|---|---|---|---|
| OB-01 Connection Center | **partial (terminal half)** | `qrconnect addon` reads the greeting and reports product, add-on version, NT8 version, protocol and the `features` list the add-on writes from what it actually offers; not-connected (1), incompatible (2) and unconfirmed (3) are separate answers, and an unknown capability from a newer add-on is reported instead of refused (15 tests) | GUI half: NT8 installations on disk, account overview, heartbeat history, reconnect/diagnostics, settings without editing `connect.json`, permission check |
| OB-02 Historical Data Studio | **partial (strong)** | CSV → partitioned Parquet/CSV, manifest with SHA-256, checkpoint/resume, abort, tick/minute/day kinds, deterministic output with a bounded-memory external sort (171 MB at 500k and at 1M bars); **pipe pull (protocol 1), both halves**: `qrconnect history` receives blocks and exports them in one step with sequence-, count- and stream-hash verification and `truncated` → `UNKNOWN`; the add-on side is `packages/core/HistoryPipe.cs` + `apps/nt8-addon/Nt8HistorySource.cs` (`BarsRequest` for minute/day and per-day ticks, prices as decimal strings, `truncated` measured at the window edges, pipe `\\.\pipe\qril-connect`), built for `net48` against NT8 8.1.8.4 with 0 errors and cross-checked against the Python side by a golden stream hash; **live pull measured 2026-12-16** on NT8 8.1.9.3: MNQ 12-26, trade day 2026-12-11, 1,380 rows for the exact session window from the bundled CME ETH calendar (2026-12-10 23:00 UTC .. 2026-12-11 22:00 UTC), protocol 1 accepted, hash matched, `truncated false`, exit 0, data partitions byte-identical over two runs; 2026-12-15 likewise 1,380 rows with 1,380 cached rows trimmed (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §6) | in-app export, batch/scheduled jobs, GUI; only mapped equity-index roots use the bundled template (others need `--calendar`) |
| OB-03 Data Integrity Laboratory | **partial (strong)** | coverage matrix, gap classification vs. session calendar, duplicates, DST shifts, OHLC/volume checks, `PASS`/`FAIL`/`UNKNOWN` with evidence, reference comparison command, **rule registry with descriptions** and a **self-contained, fully escaped HTML report** (WP-08) | integrity of a *second* ingest path; per-dataset rule-version history |
| OB-04 Contract & Rollover Studio | **partial (strong)** | delivery month parsing, `continuous` with volume/calendar roll, forward-only, never back-adjusted, source untouched (tested); **trading-hours templates** (ETH/RTH 2026, halts and half days) session-keyed coverage and `qrconnect roll-plan` (WP-13) | GUI |
| OB-05 Trade & Execution Sync | **partial (strong)** | `qrconnect executions` imports fills, collapses duplicates (counting them), separates accounts, derives FIFO round-trips as a marked derived tree (WP-12); **`qrconnect positions` / `accounts`** write broker-reported position and account snapshots as their own datasets — sign/flag conflicts fatal, refused rows counted, unreported measures absent rather than zero (release gate 5) | live sync from NT8 (needs the add-on) |
| OB-06 Quote Monitor | **partial (snapshot only)** | `qrconnect quotes` asks for one price over the history pipe (`quote.request` / `quote.snapshot` / `quote.done`), prints it with `FRESH`/`STALE`/`UNKNOWN` as exit codes 0/2/3, judges the age from the two wire timestamps rather than the reader clock, keeps an unreported bid/ask absent instead of zero, and refuses a closed pipe, a second snapshot and a lying ending; add-on side is `QuotePipe.cs` + `Nt8QuoteSource.cs` (`BarsRequest`, newest tick bar with its own stamp), 23 tests and 11 self-test checks | a surface with several instruments at once (the GUI half of WP-14), and the live stream — out of scope for good (§24.4), so the surface must never call this real time |
| OB-07 Order & Execution Gateway | **partial, unshipped** | bracket submission + `OrderGuard` (S1–S6 closed), fail-closed default; **policy source** (`qrconnect guard show\|write`, one declared key set, unknown keys and wrong types refuse the file, fail-closed twice), **dry run** (`GuardCode.DryRun`, on by default: judges and logs, registers no identifier, `WouldSend` vs `Allowed`), **reload without restart** (`OrderGuard.UpdatePolicy` keeps ledger and kill switch, `OrderPolicyWatcher` reads only on change), **`OrderGateway`** (host refusals answer `HostRefused` and reach the audit trail), **local flatten** (S8: cancels first, then one closing market order per position through the guard, content-derived identifiers, a position above the limit is refused not split, plans use `Preview` so a plan is not a permission), `/ui/orders` shows the verdict — merged to `main` (`13c8830`, 11.12.2026), part of `0.2.0.dev0`, not part of the tagged `v0.1.0`, not armed (Rule 6 release decision open) | SIM matrix run (§17.3), cancel/modify under the guard, reconciliation after an unclear status, a flatten trigger inside NT8, the release decision that arms it, no released build exposes an order endpoint |
| OB-08 Local API Gateway | **partial (strong)** | loopback-only read API `/v1/health`, `/v1/datasets`, `/v1/datasets/{name}/manifest`, `/v1/quality/{name}`, `/v1/jobs`, `/v1/jobs/{id}`, **`/v1/datasets/{name}/ticks`** (paged by `after`, one day in memory at a time) and **`/v1/events`** (server-sent job changes), OpenAPI 3.1, mock server, **bearer token on every path** (WP-07), single-use session pairing for the UI (WP-14), and the four read endpoints the desktop window needed — `GET /v1/connections`, `/v1/quotes`, `/v1/diagnostics`, `/v1/integrations/qril` | write endpoints (deliberately none), the QRIL exchange (WP-16) |
| OB-09 Developer SDK | **built, unpublished** | Python SDK + `qrconnect` CLI (33 subcommands, incl. `addon`, `history`, `quotes`, `jobs`, `config`, `logs`, `resources` and `types`), OpenAPI, demo datasets, MCP server (4 tools), `llms.txt`, 3 skills, **generated TypeScript types** and a **dependency-free TypeScript client** (`src/client.js` + `client.d.ts`: datasets, manifest, quality, ticks with `next_after` paging, jobs, SSE — checked by `scripts/check-client.mjs`), **`examples/`** (pyarrow reader, foreign-CSV importer, urllib API client, notebook, JS client) executed by the test suite | published package (PyPI/npm is a release decision), a second-language *implementation* of the format (the client consumes the API, it does not read parquet) |
| OB-10 Diagnostics & Support Center | **open items are host-bound only** | `qrconnect doctor`, exit codes as an interface, `KNOWN_LIMITATIONS.md`, **`support-bundle`**: reproducible ZIP, metadata only, redaction scanned on the bytes with a refusing guard (WP-09), now carrying `config.json`, `resources.json` and `logs.json`; **`qrconnect logs`** + `/ui/logs` (redacted on write, rotated by size, malformed lines counted, level floor and event filter); **`qrconnect resources`** (memory now/peak, CPU, threads, handles, bounded disk walk, export statistics) and the same on `/ui/diagnostics`; **`qrconnect config`** (declared key set, type/range checks, unknown keys refused, source per value) and `/ui/settings` (OB-10 rest) | the add-on's own log and the Windows branch of the process measurement, which need a Windows host |
| OB-11 Optional QRIL Integration | **partial, local half only** | off by default, a scoped and expiring pairing record, revocation that works offline, a DataVault staging directory (`qrconnect qril-prepare`), a members-only gate (account id, `qril.io` over https) and a socket-level test proving five commands make zero connections (WP-16) | the exchange: endpoint contract, membership verification on the server, revoke route, DataVault import API |

Sections §6 (chart terminal hand-over) and §7 (SI-LE registration) have **no** implementation: both
need a dataset a live NT8 produced, which is the C# half of WP-04. §10 (UI) has all twelve areas of §10.2
in their read-only form (`/ui`), each page showing only what a source exists for; the start
dashboard's write actions and a chart/graph view are open. §11 (installation) has two of its three
routes: the download bundle (`qrconnect release-bundle`) and the installer-free path — `qrconnect
agent`, the PyInstaller recipe (`apps/local-agent/`) built and run on Linux, and the two launcher
wrappers (`apps/control-center/`) — but no run on a Windows host, no signed `.exe` and no shortcut.
§13 (website) has the claim-driven generator (`qrconnect site`: five self-contained pages,
a shipped claim without a test or a runnable command stops the build) but no screenshots, video, demo or
download link. §14 (growth) has a release process and a content plan that are machine-checked, but
neither a cadence nor an article. §12 (repository standard) is met with one documented
deviation: the mandatory files are all there
(LICENSE/NOTICE/PROVENANCE/THIRD_PARTY_NOTICES/SUPPORT/ROADMAP/ARCHITECTURE/COMPATIBILITY/
KNOWN_LIMITATIONS/TRADEMARKS) together with issue and PR templates. CI carries `mypy --strict`,
the coverage gate, the determinism job, the SBOM job, **a dependency audit** (`pip-audit` over
exactly the declared runtime dependencies), gitleaks and tree hygiene; `.github/workflows/release.yml`
builds a tagged ref's wheel, sdist and download bundle and opens a **draft** GitHub Release.
Not done: test badges (a badge on a private repository renders for nobody — deferred until the
repository is public, rather than added as decoration), Windows integration runs and release
signing (both need licensed infrastructure).
The directory list is adapted rather than copied: exporters, validators and the QRIL integration
are subpackages of the one Python distribution (`qril_connect/exporters`, `/validators`,
`/integrations`, `/control_center`) instead of separate top-level packages, because they ship as
one wheel — the full mapping and the reasoning are in `ARCHITECTURE.md`. `apps/control-center/`
holds a README describing the launcher that is still to be written; the pages it would open exist
and are tested.

The CI finding from the first version of this assessment — `ruff>=0.6` unpinned, 38 style items on
`main` in files nobody touched — is **closed** by `chore/lint-gate`: `ruff==0.17.6` is pinned, the rule
set is written down in `[tool.ruff.lint] select`, and 44 items were cleaned with no behaviour change.
A lint verdict can no longer drift underneath the project.


## §5 and §24 conformance (the paragraphs no work package reports on)

§23 is delivered as this document; §12 and §17 have their own inventories (`ARCHITECTURE.md`,
`docs/TEST-MATRIX.md`). §5 (data integrity) and §24 (strategic limits) are recorded here, because
they fall out of a WP-by-WP report.

| §5 requirement | Where it lives | State |
|---|---|---|
| 5.1 canonical data contracts | 13 versioned JSON Schemas in `packages/data-contracts/schema`, `SCHEMA.md`, generated Python and TypeScript bindings with a drift gate | done |
| 5.2 mandatory fields | every field of the list is in `bar.schema.json` — `source`, `instrument`, `contract`, `bar_utc_us` (event timestamp, integer µs = the stated precision), `timestamp_semantics`, OHLC, `volume`, `timeframe`, `session` (nullable = "where available"), `dataset_id`/`export_job_id`, `schema_version`. The original timezone and the partition zone are recorded in the manifest, per dataset, because a per-row copy would be the same string a million times. `validation_state` exists in the schema but is **not** written per row: the verdict is the dataset-level quality report, and a per-row copy would drift from it | done, with one deliberate deviation |
| 5.3 export integrity | manifest before the first data file, SHA-256 per partition, `PARTIAL` on any interruption, deterministic bytes proved by test, checkpoint/resume by checksum | done |
| 5.4 reference reconciliation | `qrconnect verify` compares against an independent export and names every deviation (time shift, missing, extra, price); the *second* ingest path is the add-on half of WP-04 and has not pulled live data yet | partial — gate 2 open |
| 5.5 futures special cases | delivery-month parsing, forward-only rolls that are never back-adjusted, rollover seams with repeat-day and drift reporting, session-keyed coverage instead of day-keyed | done |

| §24 strategic decision | State |
|---|---|
| 1 free and open source, permanently | Apache-2.0, `LICENSE`/`NOTICE`/`PROVENANCE.md`, no telemetry, no network call by default |
| 2 works without QRIL | every command works offline; the QRIL integration is optional and off by default |
| 3 chart terminal and SI-LE are optional integrations | nothing in the data core references either |
| 4 no full live tick stream as a core feature | `ROADMAP.md` "Not planned"; what exists is a snapshot with a verdict (`qrconnect quotes`) |
| 5 data quality before features | `UNKNOWN` is a first-class verdict, rules are a registry with a guard, every finding carries evidence |
| 6 order execution separately security-reviewed | the guard is merged to `main` (`13c8830`), fail-closed, `DryRun` on by default, not armed; the SIM matrix is the open gate |
| 7 professional public presentation | claim-driven site generator (`qrconnect site`, build fails on an unevidenced claim); screenshots/video/demo open |
| 8 repository maintained technically, visually, organisationally | mandatory files, templates, CI (lint, types, tests, coverage, determinism, contracts, dotnet, SBOM, dependency audit, secrets, hygiene), release workflow |
| 9 no aggressive marketing | `README.md` states "pre-release, not announced, not supported"; `TRADEMARKS.md` draws the name boundary |
| 10 success measured by real utility and adoption | not measurable before a release — deliberately not tracked in the product |

## 4. Architecture: what is decided, what is open

Decided and recorded (`ARCHITECTURE.md`): add-on does not export, agent is the Python package (one
implementation, one verdict), transport is a named pipe (no port), API is loopback with a token,
order path is gated and SIM-only.

Open, and blocking before WP-04 starts coding:

| # | Open decision | Why it blocks | Owner |
|---|---|---|---|
| A1 | ~~Pipe protocol framing for history blocks vs. reusing `Frame`~~ — **decided 2026-11-23**: JSON lines, add-on greets first, contiguous `seq`, `hist.done` as the only success, optional `rows_sha256` (see `ARCHITECTURE.md`, implemented in `history.py`) | closed; the C# side implements exactly this | Technical Lead |
| A2 | ~~Where the job state lives and its schema~~ — **decided**: `~/.local/state/qril-connect/jobs` (`$QRCONNECT_JOBS`, `--state`), implemented in `jobs.py` | closed; resume, abort and the installer read the same directory | Backend |
| A3 | ~~Token/pairing mechanism for the local API~~ — **decided**: bearer token per user state, mode 0600, never in the dataset; the UI pairs with a single-use 120 s code into an HttpOnly cookie (WP-07/WP-14) | closed; `/v1/health` is authenticated too | Security |
| A4 | Whether the agent ships as a bundled executable (PyInstaller/Nuitka) and how it is signed | installer size, AV false positives, upgrade path | Full-Stack |
| A5 | NT8 history depth semantics (`BarsRequest` returns what the platform has, not what was asked) | the honest coverage claim depends on it | Technical Lead |

## 5. Licence and rights

| Item | Finding | Status |
|---|---|---|
| Foreign code | 0 shared 5-line sequences against `hunter547/ninjatrader-bridge`; 22 identical single lines are mandatory NT8 signatures | **cleared** |
| NT8 assemblies | referenced at compile time only, `Private=false`, never redistributed | **cleared** |
| Dependencies | `System.Text.Json` 8.0.5 (MIT), reference assemblies (MIT), `pyarrow` (Apache-2.0) | **cleared**, in `THIRD_PARTY_NOTICES.md` |
| Project licence | Apache-2.0, `LICENSE` + `NOTICE` in tree | **cleared** |
| Market data | the tool exports data the user already licensed from their provider; redistribution is not permitted and not offered | **cleared** — plain sentence in `README.md` (Licence) and on the website installation page |
| `.ncd` format | unofficial; a reader would depend on an unspecified layout and on unclear data rights | **UNKNOWN**, deliberately not planned |
| Trademarks | NinjaTrader, CME marks | `TRADEMARKS.md` present; website footer states non-affiliation and points to `TRADEMARKS.md` |

## 6. Historical export paths — assessment

| Path | Availability | Verdict |
|---|---|---|
| NT8 Historical Data Manager → CSV → `qrconnect export` | **works today**, tested | only path in 0.1; requires a manual step by the user |
| Add-on `BarsRequest` → pipe → agent | **does not exist** | the actual product claim; WP-04 + WP-05 |
| Direct `.ncd` read | not implemented, format unspecified | not planned until the licensing question is answered in writing |
| NT8 "Export" of tick data to CSV | works, but per-period and manual | usable for 0.1, painful for years × symbols |

Consequence for the release gate: **reference parity cannot close in 0.1.** `qrconnect verify`
compares a dataset with a second, independent export; with one ingest path the comparison agrees
with itself. Measured on the reference host on 06.11.2026: 8,339 minute `.ncd` files (60 MB), 2,142
tick files (492 MB), 148 day files, and **no CSV export at all** — so even the self-comparison has no
input. The gate needs WP-04 (add-on) or an NCD reader.

## 7. Security assessment of the existing order path

| # | Finding | Severity | Status |
|---|---|---|---|
| S1 | no local risk limits | P0 | **closed** — `OrderGuard` (qty, notional, rate) |
| S2 | no account allowlist; any account in the frame was served | P0 | **closed** — explicit list, empty = none, `SimOnly` |
| S3 | no local kill switch | P0 | **closed** — `Halt`/`Resume`, checked first |
| S4 | no local idempotency | P0 | **closed** — ledger + `Account.Orders` reconciliation |
| S5 | bracket prices not side-checked | P1 | **closed** |
| S6 | no audit trail | P1 | **closed** — capped decision log |
| S7 | no dry run | P1 | **closed** — `dry_run` is a policy field, default on, judged as `GuardCode.DryRun`; a dry run books nothing (since the `wp/wp-19` merge) |
| S8 | no local flatten | P1 | **partial** — `PlanFlatten` previews and every closing order goes through the guard, but nothing in NT8 triggers it and the cancels are counted, not sent |
| S9 | add-on sets `ConnectOnStartup=true` | P2 | **closed in Core** — `AddonSwitches.ConnectOnStartupAllowed` ist opt-in (nur ausdrückliches `1`), 6 Selbsttest-Prüfungen; die Aufrufstelle in `AddOn.cs` ist eine Zeile und wird erst mit dem net48-Build auf dem Windows-Host kompiliert |

Still open beyond the list: policy source (file/API/UI), cancel and modify under the guard,
end-to-end SIM matrix, reconciliation after an unclear submission status, and the fact that
**no released build exposes the order path at all** — which is the current, correct state.

Additional finding from this assessment, not in the WP-02 list:

| # | Finding | Severity |
|---|---|---|
| S10 | the local API had **no token and no pairing**; it relied on loopback binding alone (enforced in code and tested) | P1 | **closed (WP-07)** — bearer token on every path, 0600, outside the dataset; an explicit pairing flow remains a product task |
| S11 | the HTML quality report interpolated contract names, finding details and the dataset id into markup unescaped — third-party strings in a file the user opens in a browser (stored XSS) | P1 | **closed (WP-08)** — every value escaped, no script, no external asset, no URL; asserted by tests with hostile payloads |

## 8. Data contracts for QRIL and SI-LE

Present (13, schemas 1.0.0): `instrument`, `contract`, `session`, `bar`, `tick`, `quality_report`,
`export_manifest`, plus `execution`, `order`, `position`, `account_snapshot`, `export_job`,
`dataset_manifest` (WP-03). The schemas now also ship **typed bindings, generated from them**:
`qril_connect.contracts` (TypedDicts, `mypy --strict`) and `packages/sdk-typescript/src/contracts.ts`.
`qrconnect types --check` compares both with the schemas and exits 1 on drift, so a consumer no
longer hand-writes the mapping and a schema edit cannot leave the code behind.
All six schemas that were missing at the first inventory (`execution`, `order`, `position`,
`account_snapshot`, `export_job`, `dataset_manifest`) are present since WP-03; `dataset_manifest`
is the per-dataset manifest next to the job-level `export_manifest` and does not replace it.

What SI-LE needs and does not have yet: a **dataset registration record** (id, schema version,
provenance, validation state, rule version, approval status) and a stated rule that an imported
dataset never inherits "validated" from the act of import. Both are cheap to specify (WP-03) and
expensive to retrofit.

## 9. Feature prioritisation

**P0 — release blockers for 0.1 (no public release without them)**
1. NT8 history bridge (WP-04) — otherwise the product is a CSV converter
2. ~~Agent job engine with checkpoint/resume/abort (WP-05)~~ — **closed**, see the WP table
3. One Windows acceptance run: install, export, interrupt, resume, verify (WP-09, WP-11)
4. API token/pairing (WP-07)
5. Reference-parity statement made honest in README/website (already honest in `KNOWN_LIMITATIONS.md`)

**P1 — 0.2, the differentiator**
6. Execution/trade sync (WP-12), six missing schemas (WP-03)
7. Rollover studio + trading-hours templates (WP-13)
8. Control centre UI (WP-14) — largest single item
9. Diagnostics and support bundles (WP-09)

**P2 — 0.3+ and only with a separate gate**
10. SIM order gateway matrix (WP-15)
11. QRIL pairing and DataVault import (WP-16)
12. Website, launch artefacts, growth (WP-17/18)

## 10. Work packages, dependencies, acceptance

Each package: goal → dependencies → components → tests → acceptance. Roles: TL (NT8), BE (backend/
data), FS (full-stack), QA (quality/security), PD (product/docs).

| WP | Goal | Depends on | Components | Acceptance (evidence) | Role |
|---|---|---|---|---|---|
| **00** | depth per instrument shown before export — **done** | — | agent | `qrconnect depth` prints rows, days with data, first/last day and rows/day per contract, with `completeness UNKNOWN` and a pointer to `validate` (7 tests, synthetic source); the run on the real host is still to be recorded | BE |
| **02b** | re-sync NT8 fixes made after extraction | 02 | add-on, core | self-test 301/301 on Linux and `net48` build 0 errors on the reference host (2026-11-26) — **done, merged to `main`** | TL |
| **03** | six missing schemas + negative tests — **done, bindings generated** | — | data-contracts | 48 tests: one reference record per schema plus mutations that must be refused. The typed bindings are generated from the same schemas (`qrconnect types`, 40 tests, `--check` as a CI gate) in Python and TypeScript; no hand-written mapping remains | BE |
| **04** | NT8 history bridge — **both halves in, live pull measured on the session window** | 03, A1 (decided), A5 | add-on, core | agent: protocol 1 over the pipe, `qrconnect history` pulls and exports in one step, sequence/count/hash refused on mismatch, `truncated` → `UNKNOWN` (35 tests, stand-in add-on; unix-socket transport on POSIX). add-on: `HistoryServer` (framing, block split by rows *and* bytes, hash, `hist.error` codes) with 31 self-test checks whose golden stream hash was computed by the Python side; `Nt8HistorySource` over `BarsRequest`; `net48` build 0 errors on the reference host, self-test green on Linux/Windows (2026-12-16); **live pull measured 2026-12-16** (MNQ 12-26, trade day 2026-12-11, 1,380 rows for the exact session window 2026-12-10 23:00 UTC .. 2026-12-11 22:00 UTC from the bundled CME ETH calendar, hash matched, `truncated false`, exit 0, partitions byte-identical over two runs; 2026-12-15 trimmed from 2,529 to 1,380 rows; `docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §6). Open: only mapped equity-index roots get the bundled calendar (others need `--calendar`); tick window verified live (238 ticks inside, cached outside dropped); reference parity (gate 4) measured PASS 2026-12-16 (NT8 HDM export, 1,380/1,380, offset 0) | TL |
| **05** | agent job engine: queue, checkpoint, resume, abort, disk check — **done** | — (A2 answered: state in `~/.local/state/qril-connect/jobs`) | agent, CLI | measured: `SIGKILL` after partition 27/30 → job `INTERRUPTED`, manifest `PARTIAL` after `jobs recover`, resume writes the 5 partitions the checkpoint missed; 22 tests | BE |
| **07** | API v1 + token/pairing, jobs and manifest endpoints — **done** | 05, A3 | agent | a request without a token is 401; a non-loopback bind is refused; `/v1/jobs`, `/v1/jobs/{id}` and `/v1/datasets/{name}/manifest` tested including the id/path refusal; the UI pairs via a single-use 120 s code for an HttpOnly cookie | BE/QA |
| **08** | rule registry + HTML report — **done** | — | agent | every emitted code is registered, hostile strings stay text, the page references nothing outside itself | BE |
| **09** | installer, NinjaScript archive, uninstall, diagnostics bundle — **bundle built, Windows run open** | 05, A4 | FS | bundle: no token, no home path, no data rows, byte-identical over two runs (tested); `qrconnect release-bundle` writes `install.ps1`/`install.sh`, `uninstall.ps1`/`uninstall.sh`, the NinjaScript sources as source, the wheel and `SHA256SUMS` (17 members, built at `integration/0.2` on 2026-11-23, now on `main`); open: a real-VM run, and the PowerShell path has never executed | FS |
| **10** | Python SDK published, CLI parity — **artefact verified, upload gated** | 07 | sdk | wheel+sdist build warning-free, install into a clean venv, `demo`/`validate`/`depth`/`calendar`/`jobs`/`serve` exercised from the wheel, quickstart written (`docs/QUICKSTART.md`). `pip install qril-connect` from PyPI is Rule 8 and not done | BE |
| **11** | Windows acceptance (net48 build, reconnect, ≤10 min export) | 04, 09 | all | a dated transcript per §17.3 critical case | QA |
| **12** | execution/trade sync — **CSV path, reconciliation and snapshots done**, live path open | 03 | agent, add-on | partial fills become their own chunks, duplicates counted, derived tree separated (16 tests); `reconcile` compares a dataset with a broker statement, fails on a missing fill, stays `UNKNOWN` when the statement is a window, verifies the manifest first, and never writes into the dataset (15 tests). `positions`/`accounts` import what the account surface reported as their own datasets — a sign that contradicts the reported direction fails the export, a row without a required field is refused and counted, an unreported measure is absent rather than zero, and a timestamp without a zone is refused instead of read as UTC (15 tests, `ruleset 1.2.0`). Open: live sync from the add-on | TL/BE |
| **13** | contract/rollover studio + trading-hours templates — **done except the GUI** | 03 | agent | CME ETH/RTH 2026 templates ship and validate; sessions keyed by opening day; `halt_at` truncates the session that ends on a halt day; half days override `segments`; an early close without an override is `UNKNOWN` (10 tests). `qrconnect rollover` checks the declared rolls against the files — double-covered days and manifest drift fail the report, a calendar roll into thin volume is `UNKNOWN`, every seam is printed with its unadjusted gap (8 tests). Open: a rollover view in the control centre | BE |
| **14** | control centre UI, 12 areas, dark/light — **read-only areas complete** | 07 | FS | `/ui` carries all twelve §10.2 areas: overview, connections (add-on greeting, 2 s budget), datasets + detail, integrity (verdict and busiest codes per dataset), quotes (one snapshot on demand), trades & executions per dataset (native vs derived trees), contracts & rollover (`roll_plan`), orders & risk (explains why it is empty), API & developer (endpoint map), QRIL (pairing status), jobs, diagnostics, settings (read-only paths), limits; pairing by single-use code + HttpOnly cookie; CSP, no JS, every value escaped (including dataset names on the new sub-pages); light mode from one stylesheet, contrast ≥4.5:1 asserted. Open: **write** actions, a chart/graph view (needs a plotting dependency) | FS |
| **15** | SIM order gateway: matrix, cancel/modify, reconciliation | 12, security review | add-on, agent | the §17.3 order matrix passes on the host; kill switch demonstrated | TL/QA |
| **16** | QRIL pairing — **local half done, members-only gate in place, transport open** | 07, 15 | agent, QRIL | a fresh install has no endpoint and no token; `pair` refuses because no exchange contract exists; `pair adopt` requires an account id, accepts only qril.io over https, and stores a scoped, expiring token with fingerprint-only output; a loopback dev pairing cannot stage data; `pair revoke` deletes the record offline; `qril-prepare` refuses without an active member pairing, stages metadata plus checksums (data only with `--include-data`) and says "nothing has been sent"; a socket-level test proves five commands make zero connections (22 tests). Open: endpoint contract, membership verification, revoke route, DataVault import API, and a monitor-based check on a real machine | BE |
| **17** | website, docs, launch artefacts, checksums — **claim-driven generator done, media open** | 09, 10 | PD | `qrconnect site` builds five self-contained pages from `website/claims.json`; a shipped claim without a resolvable test or a runnable command stops the build; planned claims cannot carry evidence; output is deterministic; the gate runs in CI (14 tests). Open: screenshots, product video, interactive demo, download link | PD |
| **18** | growth: releases, discussions, SEO, benchmarks — **process documented and machine-checked** | 17 | PD | `docs/RELEASE-PROCESS.md` (every step is a real command, asserted) and `docs/CONTENT-PLAN.md` (ten articles, each citing only existing claim ids, asserted); benchmark rules already in `BENCHMARK.md`. Open: the cadence itself, which needs a published release, and the articles | PD |

## 11. Effort estimate

Assumption, stated because every estimate needs one: **one experienced developer at 4 productive
days per week**, working alone, on this machine plus a licensed Windows host. Ranges, not dates.

| Block | Person-days |
|---|---|
| 0.1 completion (WP-00, 03, 04, 05, 07, 09, 11) | 34 – 48 |
| 0.2 (WP-08, 12, 13, 10) | 24 – 36 |
| 0.3 (WP-14 UI, 15 gateway) | 38 – 58 |
| 1.0 hardening + launch (WP-16, 17) | 20 – 30 |
| **Total to a defensible public 1.0** | **116 – 172** |
| Growth (WP-18) | continuous |

Local agent, installer and the net48 verification dominate the 0.1 share; they are also the parts
that cannot be tested on this Linux host, which is why the estimate carries a wide band.

## 12. Publication gates (no release before all of these)

1. Security and licence review closed (§5, §7 — S7–S10 included).
2. Standalone installation and clean uninstall on a fresh Windows VM.
3. A working historical export from NT8 **without** a manual CSV step.
4. Reference parity documented: either two independent ingest paths agree, or the README states in
   one sentence that 0.1 has one path and what that means.
5. Trade sync at least as a standalone export.
6. API documentation a stranger can follow without reading the source.
7. Verified release artefacts: tag, SHA-256 sums, changelog, compatibility matrix.
8. Website live, GitHub documentation complete, `KNOWN_LIMITATIONS.md` current.
9. Every claim on the website traceable to a test or a measured run.
10. No telemetry, no network call on by default (verified with a network monitor, not by reading code).

> **Measured 2026-11-26:** gate 10 is **PASS** (zero outbound connections under `strace`, with a
> positive control) and gate 7's artefacts are verified (bundle 17 members, `SHA256SUMS` 16/16,
> clean-venv install + demo + validate). Both runs and their commands are in
> `docs/TEST-MATRIX.md` §17.4; the script is `scripts/gate10-no-network.sh`.
>
> **Measured 2026-12-16:** the integration line is merged into `main` (`13c8830`); `v0.1.0` is
> tagged on `24cb008` (data core only, `main`). On `main` @ `7dc1146`: **711 pytest checks**
> green, C# core builds `netstandard2.0` with 0 errors and the self-test is **301 checks** green.
>
> **Measured 2026-12-17 (release 0.2.0):** **720 pytest checks** green (coverage 90.23 %),
> mypy `--strict` clean, ruff clean, 13 schemas with both bindings matching, C# core builds
> `netstandard2.0` with 0 errors and the self-test is **304 checks** green. `v0.2.0` is tagged on
> `8217a1a` (17.12.2026); CI/release workflows run the contract step from the wheel. PyPI upload
> and the CI PyPI job stay disarmed (release decision).
>
> **Measured 2026-12-19 (0.2.0 line, rerun on `8217a1a` + `fix/windows-tzdata-dependency`):** gate 6
> PASS (19/19 documented paths), gate 8 PASS (17/17 quickstart steps), gate 10 PASS (0 outbound
> connections, positive control fires), wheel+sdist+bundle built (17 members, `SHA256SUMS` 16/16),
> 720 pytest checks (723 on the tzdata fix branch), mypy clean, ruff clean, both TypeScript checks
> pass. The PowerShell installer was exercised in a **fresh Windows profile** (new local user, no
> prior state): first run exposed a missing `tzdata` dependency on Windows (`demo` failed after a
> green `doctor`); fixed on `fix/windows-tzdata-dependency` — rerun install → doctor → demo →
> validate → uninstall all as documented (`docs/TEST-MATRIX.md` §17.4b).
>
> **Measured 2026-12-19 (release 0.2.1):** patch on the 0.2 line: `tzdata` for Windows, honest
> zoneinfo doctor check, add-on switch file in `%LOCALAPPDATA%`, English comments/docstrings,
> refreshed gate matrix/limitations. 723 pytest checks green, self-test 309 checks green,
> `netstandard2.0` and `net48` build 0 errors, WPF control centre 0 warnings/0 errors.
> **Gate status now:** 3 PASS (live pull 2026-12-16), 4 PASS (reference parity 1,380/1,380),
> 5 PASS, 6 PASS, 7 PASS (v0.2.0 tagged, artefacts verified), 8 PASS (page live; quickstart 17/17),
> 9 PASS (build gate), 10 PASS. **Open:** gate 1 (licence sign-off by the maintainer; S8 flatten
> trigger partial, order path not armed), gate 2 (fresh Windows VM; fresh profile measured
> 2026-12-19) and the publication decisions (public repository, PyPI upload, release approval).

---

## Status summary in one table

| Level | Statement |
|---|---|
| What is genuinely done | Python data core (**720 tests** on `main`, measured 2026-12-17; 711 on `7dc1146` on 2026-12-16; `integration/0.2` was 709 on 2026-11-25; mypy `--strict` clean, ruff pinned and green, coverage 90 %, wheel builds and installs clean, **streaming validator**: 92.6 MB at 500k bars and 89.4 MB at 150k on one fixed input; **streaming export with an external sort**: 171 MB at 500k *and* at 1M bars (was 314/561 MB), partition hashes unchanged), generated Python + TypeScript contract bindings with a drift gate, pipe protocol 1 with the agent half of the NT8 history bridge, C# core + guards (**304 self-test checks**, measured 2026-12-17), governance, provenance/licence audit, NT8 fixes re-synced, job engine, source depth, trading-hours templates + session-keyed coverage, roll plan, read-only API with single-use-paired control centre, support bundle, position/account snapshot exports, WPF control centre, export queue and order path (merged, not armed) |
| What is one step away | the tagged **0.1.0** is the data core; **0.2.1** (`main`) is the 0.2 line plus the Windows tzdata fix, profile switch path and English comments, with the add-on's live history pull measured on 2026-12-16; the clean-VM and SIM-order parts of the Windows acceptance run (`docs/WINDOWS_ACCEPTANCE.md`) remain open |
| What makes it a product rather than a converter | the NT8 history bridge (WP-04/05) and the installer (WP-09) |
| What makes it competitive | the integrity laboratory (partly done), execution sync, the UI |
| What must not be claimed | "live" streaming, completeness without a calendar, a supported NT8 version, armed order entry (reference parity is measured PASS since 2026-12-16, gate 4) |
