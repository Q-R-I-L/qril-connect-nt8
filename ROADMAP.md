# Roadmap

No dates. Two reasons: the project has one maintainer, and a date on this page
would be a promise nobody can keep. Ordering and release gates are binding; timing
is not. Items move up only when a gate below them is closed.

Legend: `[ ]` planned · `[~]` in progress · `[x]` done · `[—]` not planned

Ordering, dependencies and effort come from `docs/GAP-ASSESSMENT.md` (the master plan's §23
deliverable): what exists, what is missing, what blocks a release and in which order.

## Now — foundation

- [x] Repository, licence, provenance, contribution and security rules (WP-01)
- [x] Extraction of the existing Core / add-on / self-test, with provenance and
      security audit (WP-02) — merged to `main` (`13c8830`, 11.12.2026); the audit is
      `docs/audit/WP-02-EXTRACTION-AUDIT.md`
- [x] Re-sync of the NT8 fixes made after the extraction: account state change as a publish
      trigger, cap on the per-instrument counter block (WP-02b) — merged to `main` (`13c8830`);
      self-test 304/304 green (Linux, measured 2026-12-17), `net48` build 0 errors on the
      reference host (measured 2026-11-26)
- [x] Canonical data contracts: thirteen schemas plus the rules a schema cannot express
      (`packages/data-contracts/`), with 48 negative tests (WP-03), and **generated** Python and
      TypeScript bindings (`qrconnect types`; `--check` fails the build when a schema changed
      without regenerating them)
- [x] Data source depth measured per instrument and shown before any export (WP-00):
      `qrconnect depth --csv … --tz …` prints rows, days with data, first/last day and
      rows/day per contract, and states `completeness UNKNOWN` unless `validate` judges it.
      Measured on a synthetic 40-session source; the real-host run is still to be recorded.

## Release 0.1 — "Export that tells you the truth"

The first public release, and it contains **no NT8 add-on**. Slicing recorded in
`QRIL-CONNECT-RELEASE-0-ABNAHME-2026-11-06.md`: the only part that can be tested completely and
repeatedly on a machine without NinjaTrader is the data core, so that is what ships — with a
manifest, a coverage matrix and a reference comparison instead of a feature list.

- [x] Data contracts before code: seven versioned schemas + `SCHEMA.md`
- [x] Partitioned CSV/Parquet writer (`bars/<instrument>/<contract>/<YYYYMMDD>`), byte-identical
      over two runs (test)
- [x] Export manifest with SHA-256 per file, written before the first data file; `PARTIAL` on abort
- [x] Checkpoint and `--resume`
- [x] Coverage matrix and gap classification against a session calendar; market closures are not
      gaps; unknown completeness is `UNKNOWN`, never `PASS`. Versioned rule registry and a
      self-contained, fully escaped HTML report (WP-08)
- [x] Reference comparison against an independent NinjaTrader export (`qrconnect verify`)
- [x] Tick data export (`--kind tick`): last/bid/ask, exact-repeat duplicate identity, per-day coverage
- [x] Continuous series as derived data only, forward-only roll, never back-adjusted
- [x] Read-only loopback API with OpenAPI 3.1 and a mock server; non-loopback bind refused (test).
      Ticks are paged (`/v1/datasets/{name}/ticks?after=…`) and job changes are pushed as
      server-sent events (`/v1/events`) — the stream reports changes, `/v1/jobs` the history
- [x] Read-only MCP server (four tools) and three agent skills + `llms.txt`
- [x] Demo dataset with exactly three deliberate defects, asserted by a test
- [x] Examples that run (`examples/`, OB-09): a pyarrow reader, a foreign-CSV importer, a urllib
      API client, a notebook and a JavaScript client example — executed by `tests/test_examples.py`
      against the synthetic demo, so a broken example fails the build
- [x] Packaging: wheel + sdist, install and uninstall verified in a clean venv
- [x] CI: three operating systems, `mypy --strict`, coverage ≥ 85 %, secret scan, tree hygiene,
      determinism job, SBOM
- [x] A second, independent ingest path — the reference-parity gate is closed by measurement
      (2026-12-16): `qrconnect history` pulled MNQ 12-26 1m for trade day 2026-12-11 from a running
      NT8 8.1.9.3 over protocol 1 (add-on `BarsRequest`), NT8's own Historical Data Manager exported
      the same day via Tools → Export → Historical Data (`MNQ_12-26_2026-12-11_last.csv`, headerless
      `YYYYMMDD HHMMSS;O;H;L;C;V`), and `qrconnect verify --reference … --tz UTC` reported
      **reference rows 1380, dataset rows 1380, matched 1380 (100.0 %), best offset 0 min,
      status PASS, summary {}**. `load_reference_csv` had to learn the headerless NT8 layout and
      the `%Y%m%d %H%M%S` timestamp; one regression test. An `.ncd` reader stays not planned while
      the licensing question is unanswered.
      Evidence: `docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §7.

Release gate for 0.1: an export can be produced, interrupted, resumed and verified by hash; the
tool says which part of the data it could not judge; and no README claim lacks a test.

## Release 0.2 — the add-on

- [x] Agent job engine: queue, checkpoint, resume, cancel, disk check (WP-05) — on
      `wp/wp-05-job-engine`. A killed worker is `INTERRUPTED`, not lost; a cancelled job stops
      between partitions with a `PARTIAL` manifest; resume skips the partitions whose checksum
      matches. No scheduler, and no write path into the queue: the agent has to be the only writer
      before anything asynchronous can submit or cancel work.
- [~] NT8 history bridge (WP-04): **both halves are in and a live pull has run**. The agent speaks
      protocol 1 (`hist.request` / `hist.block` / `hist.done` / `hist.error`), verifies sequence,
      counts and stream hash, and `qrconnect history` pulls and exports in one step (35 tests
      against a stand-in add-on). The add-on side is `packages/core/HistoryPipe.cs` (framing,
      block split by rows *and* bytes, hash, named pipe `\\.\pipe\qril-connect`) plus
      `apps/nt8-addon/Nt8HistorySource.cs` (`BarsRequest`: minute/day per window, ticks day by
      day, `truncated` measured at the edges). Proven: the `net48` build has 0 errors against
      NT8 8.1.8.4/8.1.9.3, the self-test is 304 green on Linux (measured 2026-12-17), the C#-written
      frames are read and hash-verified by the agent (`scripts/check_history_frames.py`), and
      **measured 2026-12-16 on the trading host**: MNQ 12-26, trade day 2026-12-11, 1,380 rows
      over protocol 1 from a running NT8 8.1.9.3 for the exact session window (2026-12-10 23:00 UTC
      .. 2026-12-11 22:00 UTC) computed from the bundled CME ETH calendar; hash matched,
      `truncated false`, exit 0, data partitions byte-identical over two runs; 2026-12-15 likewise
      1,380 rows with 1,380 cached rows trimmed (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §6).
      **Open:** only the mapped equity-index roots use the bundled ETH template (others need
      `--calendar`); plus the separate Windows acceptance runbook / fresh-VM gate.
- [x] Trading-hours templates and session-keyed coverage (WP-13, first half): CME equity ETH and
      RTH 2026 under `packages/data-contracts/calendars/`, `qrconnect calendar` to inspect them,
      halts and half days expressed as `halt_at` / `segments`, sessions identified by the day they
      open. Roll decisions were already recorded by `continuous` (rule, day, from/to) in the
      manifest, and `qrconnect roll-plan` shows those decisions before a series is written.
- [~] Python SDK release (WP-10): wheel and sdist build without warnings, install into a clean
      venv, templates ship inside the package, quickstart written and verified. PyPI upload waits
      for the release decision (Rule 8).
- [x] Diagnostics half of WP-09: `qrconnect support-bundle` — a reproducible ZIP with dataset and job
      metadata, redacted paths and a token scan that refuses to write if the scan finds a hit
      (`wp/wp-09-support-bundle`)
- [~] Installer, NinjaScript import archive, uninstall (WP-09, second half): `qrconnect
      release-bundle` writes `install.ps1`/`install.sh`, `uninstall.ps1`/`uninstall.sh`, the
      NinjaScript sources, the wheel and `SHA256SUMS` — 17 members, built and inspected at
      `integration/0.2` on 2026-11-23. Windows run measured: install/uninstall exit 0 on
      `vmd210001` (2026-12-16, `C:\qril\qcn-install-test`) and in a fresh Windows profile
      (2026-12-19, after fixing the missing `tzdata` dependency on Windows; `docs/TEST-MATRIX.md`
      §17.4b). Open: a fresh Windows **VM** (gate 2) and a signed `.exe`.
- [x] Rollover report (WP-13, second half): `qrconnect rollover` checks the declared rolls against
      the files (double-covered days, manifest drift), prints each seam with both volumes and the
      unadjusted gap, and flags a calendar roll into thin volume. The GUI half is part of WP-14.
- [x] Installer-free path for the data core, bundled as one executable (`apps/local-agent`):
      `qrconnect agent` is the entry point, `qril-connect-agent.spec` the PyInstaller recipe that
      freezes it together with the package data (calendars, `openapi.json`), `pyarrow` and Python —
      the target machine needs neither Python nor .NET. Built and run on Linux (version, doctor,
      control centre); the Windows `.exe` is built by the Windows CI job and has not run on a
      licensed host yet, so code signing and the shortcut stay open
- [x] `apps/control-center` launcher: `launcher.sh` and `launcher.cmd` are the double-clickable
      targets, and both only forward to `qrconnect agent` — it resolves the roots, starts the same
      server as `serve`, opens the single-use pairing URL in the default browser and stops what it
      started when the window closes. A busy port is reported, never reused: another process's
      pairing code expired with that process. `tests/test_agent.py` (9 checks, real pairing over
      HTTP, port released on exit) and `tests/test_launcher.py` hold it
- [ ] Decision on the `.ncd` reader, with the licensing question answered in writing first

## After 0.2

- [x] Execution and trade sync as a standalone export, de-duplicated (WP-12) — CSV in, native
      fills and derived FIFO round-trips out, one dataset with `native`/`derived` marked files.
      Reconciliation against a broker statement is in (`qrconnect reconcile`, report only, never a
      repair). Live sync from the add-on is still open.
- [x] Position and account snapshots as standalone exports (`qrconnect positions` / `accounts`,
      OB-05) — what the account surface *reported*, per moment, with manifest and quality report.
      A sign that contradicts the reported direction is fatal, a row missing a required field is
      refused and counted, an unreported measure stays absent (zero is never used as a stand-in).
      Release gate 5 is closed by this: the trade sync exists as a standalone export. Open: no live
      sync, and `completeness` stays `unverified` — whether the file holds every open position can
      only be judged against the broker
- [~] Connection center (OB-01): **the terminal half is in** — `qrconnect addon` connects, greets and
      reports product/version/NT8 version/protocol/capabilities, with not-connected (1),
      incompatible (2) and unconfirmed (3) as separate answers. The add-on writes a `features` list
      of what that build actually offers. Open: the GUI half — NT8 installations found on disk,
      account overview, heartbeat history, settings without editing files — which needs the
      Windows host.
- [~] Quote monitor (OB-06): **the snapshot half is in** — `qrconnect quotes` asks the add-on for
      one price over the same pipe as history and prints it with a `FRESH`/`STALE`/`UNKNOWN`
      verdict (0/2/3 as exit codes). The age is judged from the two timestamps the add-on reports,
      never from the reader's clock; an unreported bid/ask stays absent and is named as such; an
      add-on without a quote source refuses by name. Open: a screen that shows several instruments
      at once (that needs the GUI half of WP-14), and the live stream, which stays out of scope for
      good (§24.4).
- [~] Control centre UI (WP-14): **read-only areas complete** — `/ui` now carries all twelve
      areas of §10.2: overview, connections (the `qrconnect addon` greeting, 2 s budget), datasets
      and detail, integrity (verdict plus busiest codes per dataset), quotes (one snapshot on
      demand), trades & executions per dataset (native and derived kept apart), contracts &
      rollover per dataset (`roll_plan`), orders & risk (a page that says why it is empty), API &
      developer (the endpoint map), QRIL (pairing status), jobs, diagnostics (`doctor_lines`),
      settings (read-only effective paths) and limits. Paired by a single-use code and a session
      cookie; server-rendered, no JavaScript, every value escaped; light mode from the same
      stylesheet with an asserted contrast floor. Open: every **write** action, and a chart/graph
      view — a graph needs a plotting dependency this release does not carry.
- [~] Launch artefacts (WP-17): the site is generated from `website/claims.json` and refuses to
      build a shipped claim without a test or a run behind it; CI runs the gate. Open: screenshots,
      product video, interactive demo, and the real download link once a release exists.
- [~] Release process and content plan (WP-18): documented, and both are machine-checked — the
      process may only name real CLI commands, the content plan may only cite existing claims.
      Open: the monthly cadence itself, which starts with the first published release.
- [x] Diagnostics & support centre (OB-10, rest): `qrconnect logs` and `/ui/logs` read an event
      log that is redacted on write and rotated by size; `qrconnect resources` measures this
      process (memory now and peak, CPU, threads, handles), the dataset and state directories
      (bounded walk, "at least" when it stops) and the export counts; `qrconnect config` validates
      a declared key set and `/ui/settings` shows every effective value with its source; the
      support bundle carries `config.json`, `resources.json` and `logs.json` and stays
      byte-identical for the same state. Open: nothing live — an NT8 add-on's own log and the
      Windows half of the process measurement need the Windows host.
- [x] TypeScript SDK (WP-03b): generated types (`src/contracts.ts`, re-derived from the schemas,
      checked by `node scripts/check.mjs` — no toolchain, no hand-written mapping) **and a client**
      (`src/client.js` + `src/client.d.ts`): typed calls for health, datasets, manifest, quality,
      ticks and jobs, `iterateTicks()` paging by `next_after`, `events()` parsing server-sent
      events across chunk boundaries. `scripts/check-client.mjs` checks paths against
      `openapi.json`, declarations against the runtime and behaviour against a stubbed fetch.
      Open: not published to npm (release decision), and not compiled here — this build has no
      TypeScript toolchain, so the declaration file is checked, not type-checked
- [x] Streaming validator: the report used to hold every row (~1.3 KB/row, 636 MB at 500k bars).
      `validate_dataset` now folds one partition at a time and keeps a session summary instead —
      92.6 MB at 500k bars and 89.4 MB at 150k, measured on one fixed input, with report equality
      asserted in `tests/test_streaming_validate.py`. The exporter folds its partitions while
      writing them (140.4 instead of 218.5 MB at 150k bars)
- [x] Streaming export: the bar list is no longer held. An external sort (`sorter.py`: bounded
      buffer, sorted runs on disk, k-way merge) writes partitions as the merged stream crosses a
      day boundary. Measured on one fixed input: 500k bars 314 MB → 171 MB, 1M bars 561 MB → 171 MB
      — the peak no longer follows the row count — with all partition hashes unchanged and a test
      asserting that the spilled and in-memory paths write identical bytes. The cost is temporary
      disk (the size of the source) and ~26 % more time at 1M rows; both are in `BENCHMARK.md`

## Windows Control Center — the GUI order of 2026-11-24

Source: `QRIL-Connect-NT8-Hermes-Enterprise-Auftrag-Windows-GUI-2026-11-24.docx` (native Windows
WPF app plus an NT8 mini panel). Sequence and gates come from `docs/ui/UI-00-AUDIT-IA.md`; the
order itself forbids any schedule promise before UI-00.

- [x] **UI-00 — Audit and IA**: screen inventory against the endpoints that actually answer
      (status `served`/`partial`/`blocked` per area), the nine-state model, the runtime decision
      measured (WPF `net8.0-windows` compiles on the Linux host with `EnableWindowsTargeting`,
      0 errors; running and the `net48` add-on build stay Windows-only), and the security-gate
      matrix. It also found that four areas — Connections, Quotes, Diagnostics, QRIL pairing —
      have no `/v1` endpoint at all, and that `API_MAP` advertised a quality path the server
      does not answer.
- [x] **UI-01 — Design system**: `design/tokens/qril-connect.tokens.json` +
      `design/i18n/strings.json` are the only source; `design/tools/gen_theme.py` generates the five
      WPF dictionaries and `--check` fails on drift. `QRIL.Connect.DesignSystem` builds with 0 errors
      (XAML markup-compile included), 34 tests enforce both palettes above 4.5:1/3:1, complete `en`/`de`
      parity and no raw hex in a view. Visual acceptance against Design 01–03 needs the Windows host.
- [~] **UI-02 — Native shell**: WPF app with all eleven areas, connection bar, status bar and one
      state mechanism for Loading/Offline/Permission Denied/Error/Unknown. Nine views now read the
      agent — the four areas that had no endpoint (connections, one quote, diagnostics, QRIL pairing)
      got one, and Health, QRIL and the quote monitor use them; Trade sync and Limits state why they
      have nothing to read (Limits by design). Builds with 0 warnings/0 errors on this host. Open:
      Windows run, DPI matrix, screen reader, installer/uninstaller and signing.
- [x] **UI-03 — Historical & Integrity**: `POST /v1/jobs` queues a real export (validated before it
      is stored), `…/cancel|resume` stop and re-queue it, `/v1/sources` lists the CSVs a picker can
      offer, the server drains the queue in-process, and the WPF export studio plus the job actions
      are in the window. Progress shows `written / total` because the export states its partition
      count — a percentage over a count, not an estimate. Open (Windows only): the native NT8
      reference comparison.
- [x] **UI-04 — Trade sync read-only**: `GET /v1/executions` lists the datasets whose trees hold
      executions, derived trades, positions or accounts, with the counts their manifests state, and
      the window shows them. Open by design: a *live* order/position read through the API does not
      exist, and the sync from NinjaTrader is still the add-on's job (WP-05b writes the snapshots).
- [~] **UI-05 — Risk-gated orders**: the agent side is in — the policy file (`qrconnect guard`),
      a guard that judges every order before it becomes a frame (`enabled`, `dry_run`, `sim_only`,
      account allowlist, quantity, notional, rate, client-order-id), `/v1/policy` for the verdict and
      `POST /v1/orders` for preview/submit, plus the WPF ticket whose Send button exists only when
      the agent says ARMED. The add-on answers `order.submit` on the same pipe (`OrderPipe.cs`,
      feature `orders`, `order.ack`/`order.rejected`) and the C# self-test drives it end to end.
      Open: the live run against NT8 (net48 build + SIM matrix, Windows host only), flatten under
      the guard, and the release decision that arms it.
- [~] **UI-06 — QRIL & SI-LE**: `GET /v1/integrations/qril` exposes the pairing record and its
      problems (offline, nothing is sent) and the window renders it; the exchange itself — endpoint
      contract, membership check on the server, DataVault import — is still unimplemented by design.
- [~] **UI-07 — QA & handover**: Windows-Lauf 2026-12-16 auf `vmd210001` gefahren (WPF-Publish
      `win-x64`, `qrconnect serve` an Loopback mit zwei echten Live-Pull-Datasets): Offline-Zustand,
      `Connected` (en/Dark), `Verbunden` (de/Light) mit Screenshots belegt, Close/Reopen mehrfach,
      zwei Fehler behoben (Fußzeile zeigte Konstanten statt angewandtem Theme/Sprache; Spalte
      „Exportstatus" bei 1024 px beschnitten). Belege und offene Punkte:
      `docs/ui/UI-07-QA-UND-UEBERGABE.md`; offen bleiben DPI-Matrix 125–200 % auf 1920×1080 und
      1366×768, Screenreader-/Tastaturlauf, Installer/Signatur, freigegebene Design-Screenshots.

## Later — and only with a separate security review

- [~] Order gateway, SIM only: account allowlist, quantity and notional limits, kill switch,
      dry run, audit trail (WP-15) — **the gate, its policy file and the dry run are in**, merged
      to `main` (`13c8830`, 11.12.2026) and part of `0.2.0.dev0`, but not released and not armed
      (Rule 6: the release decision is open): `qrconnect guard show|write`
      writes the one file the guard reads, an unknown key or a wrong type disables orders instead
      of limiting them, `dry_run` stays on unless switched off in writing, a policy reload keeps
      the identifier ledger and the kill switch, and the flatten plan (audit S8) goes through the
      same guard — a position above the limit is refused, never split. Open: the SIM order matrix
      of §17.3, cancel/modify under the guard, reconciliation after an unclear status, a flatten
      trigger inside NT8, and the release decision that arms the endpoint
- [~] Optional QRIL pairing (WP-16), **local half shipped**: off by default, a scoped and expiring
      record, revocation that works offline, and a staging directory for a DataVault import
      (`qrconnect qril-prepare`). Open: the exchange itself — endpoint contract, revoke route and
      the import API on the QRIL side.

Live order submission is not on this roadmap. It requires a review that does not
exist yet.

## Not planned

- [—] Live tick streaming to external chart terminals as a core feature. The
      platform's delivery path adds tens of seconds of latency; a product that
      calls that "live" is lying. Snapshot quotes only.
- [—] Bundling or redistributing NinjaTrader binaries or market data.
- [—] Telemetry, analytics, crash reporting or any network call that is on by
      default.
- [—] A hosted cloud service for exported data.
- [—] An NCD/offline reader built on an undocumented file format, until the
      licensing question is answered in writing. If it ever ships, it ships as a
      separate optional component with its own notice — never in the core.
      (This is why 0.1 takes NT8's own CSV export as input and does not read
      `db\minute` or `db\tick` directly. See `KNOWN_LIMITATIONS.md`.)
- [—] Paid tiers gating features that were promised as free.

## How items leave this page

An item is `[x]` only when its acceptance criterion was demonstrated — a command
output, a test name, a hash, a screenshot with a date. "Implemented" without
evidence stays `[~]`, and the pull request says what is still missing.
