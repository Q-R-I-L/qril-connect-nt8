# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versioning: [Semantic Versioning](https://semver.org/). Dates are release dates;
entries under *Unreleased* are on `main` but not published.

## [Unreleased]

### Release tooling and documentation

- `docs/releases/<tag>.md` carries the curated release notes; `release.yml` uses that file as the
  draft-release body when present and appends the SHA-256 sums of the attached wheel, sdist,
  bundle and `SHA256SUMS` (falls back to a note pointing at `CHANGELOG.md`). `v0.2.1` is the first
  release with notes in `docs/releases/v0.2.1.md`.
- `docs/audit/RELEASE-SIGNOFF-0.2.1.md`: the one-page maintainer sign-off (gate evidence,
  S8 partial disposition, open gate 2, order path unarmed).
- Website installation page states that market data is never bundled and exported datasets stay
  under the provider's licence; the footer states non-affiliation with NinjaTrader Group, LLC and
  points to `TRADEMARKS.md` (closes the two open wording items in GAP §5).

## [0.2.1] — 2026-12-19

### Fixed — a clean Windows install could not load any time zone (`qrconnect demo` failed)

- `pyproject.toml` declared only `pyarrow>=14`. Windows has no system IANA time-zone database;
  `zoneinfo` needs the `tzdata` package there. Measured 2026-12-19 in a brand-new Windows
  Server 2025 profile (`vmd210001`, user `qcnaccept`, wheel 0.2.0 from `main`): `install.ps1`
  exit 0 and `qrconnect doctor` ok, then `qrconnect demo` exit 1 with
  `ModuleNotFoundError: No module named 'tzdata'`. The dependency is now
  `tzdata; sys_platform == 'win32'`; after installing from the rebuilt wheel (pyarrow 26.0.1,
  tzdata 2026.6) `demo` exit 0 and `validate` clean 0 / with_calendar 2 / no_calendar 2.
- `doctor_lines` called `find_spec("zoneinfo")`, which is always true because the module is
  stdlib. It now loads a real zone (`America/Chicago`) and reports `[ok] zoneinfo tzdata <version>`
  or `[MISSING] zoneinfo … install tzdata` — the old check said ok on a machine where the next
  command failed. Three regression tests; fresh-profile evidence in `docs/TEST-MATRIX.md` §17.4b.

### Changed — comments and docstrings are English for the public repository

- All German comments and XML doc comments in `packages/core`, `apps/nt8-addon`, `tests/selftest`
  and the remaining German comments/docstrings in `packages/sdk-python` and `scripts/` were
  translated (WP-02 audit gate). Code tokens, identifiers and string literals (German log/reason
  text) are unchanged — proven by stripping comments from `HEAD` and the working tree and comparing
  the remaining token streams for every changed C# file; `netstandard2.0` and `net48` build with
  0 errors, the self-test is 309 checks green, ruff/mypy clean, control-centre projects 0/0.

### Changed — the add-on's optional switch file lives in the user profile

- `AddOn.cs` read and wrote its switches only at `C:\qril\connect.json`, which needs
  administrator rights on a fresh Windows machine (WP-02 audit gate). The preferred path is now
  `%LOCALAPPDATA%\QRIL Connect\connect.json` (`AddonSwitches.PreferredConfigPath` /
  `ResolveConfigPath`); the legacy path is still read while only it exists, so an existing
  installation keeps its switches. Add-on and runtime share one reader (`AddonConfig.ReadText`).
  5 self-test checks for the path rules; self-test 309 checks green, `netstandard2.0` 0 errors.

## [0.2.0] — 2026-12-17

### Fixed — the contract-bindings step passes from an installed wheel

- `ci.yml` and `release.yml` ran `qrconnect types --check` after installing the package; the
  generator resolved schemas relative to its installed module path and reported "schemas not found
  — pass --schemas <dir>". Both steps now name the repository's schema directory explicitly
  (`packages/data-contracts/schema` from the root, `../data-contracts/schema` from
  `packages/sdk-python`). Verified from the installed wheel: `13 schemas, both bindings match`.

### Known state — trading-gate lock in production

- Since 2026-12-17 12:22 UTC the position is flat and the fills net to 0, so the data cause of
  the gate lock is gone. The gate itself remains `armed=0` until an admin arms it via
  `POST /api/connector/v1/trading-gate` with `confirm='ARM'` and a reason — a trading action, not
  part of this release.

### Fixed — the lint gate is green on the 0.2 tree

- Two ruff findings that arrived with the 2026-12-16 history work (`I001` in `cli.py`, `SIM102` in
  `history.py`) are fixed; no behaviour change. `ruff check packages/sdk-python` reports no findings
  on the released tree.

### Fixed — the add-on trims history to the exchange session and stops flagging a full session truncated

- `Nt8HistorySource.FetchBars`: on a day inside NT8's cached live series `BarsRequest` returns the
  whole cached series (measured 2026-12-16: request 2026-12-15 → 2,529 rows across three calendar
  days). Rows outside the requested window are now dropped and counted in the note.
- `qrconnect history` computes the exchange-session window from the session calendar (bundled
  CME equity-index ETH template for ES/MES/NQ/MNQ/YM/MYM/RTY/M2K, overridable with `--calendar`)
  and sends `window_start_us`/`window_end_us` in `hist.request`; the add-on trims to exactly that
  window (both edges inclusive) and the response records the request fields. Without a window the
  add-on keeps the UTC-day behaviour.
- The `truncated` check compared the first/last row against 00:00–24:00 UTC and therefore flagged
  every complete trading day (the session ends before midnight and starts after the opening
  auction) → exit 3 `UNKNOWN`. With a window it now measures against the window edges with one
  bar length of tolerance; without one it requires data on the first and last requested local day.
- Built `net48` 0 errors on the reference host, deployed to the trading host add-on and re-measured
  live (`b467fa2`): 2026-12-11 and 2026-12-15 both return 1,380 rows, `truncated false`, exit 0,
  hash matched, session spans 23:01 UTC (day before) .. 22:00 UTC, partitions byte-identical over
  two runs (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §6). An earlier trim against the UTC day
  (`b74a47e`) removed the first 59 minutes of a session and was superseded.
- Tick pulls (`--kind tick`) now carry the same session window: the add-on splits the window into
  day segments, requests each segment and drops ticks outside `[window_start_us, window_end_us]`.
  Measured live 2026-12-16 on a 4-minute window (21:44–21:48 UTC): 238 ticks, all inside the
  window, `truncated false`, 309,318 cached ticks outside the window dropped. A historical tick
  request for 2026-12-11 returned NO_DATA (NT8 has no tick history loaded for that day — data
  availability, not a window failure).

### Fixed — `qrconnect verify` reads NinjaTrader's headerless reference export; gate 4 passes

- NinjaTrader's Historical Data Manager export has no header (`YYYYMMDD HHMMSS;open;high;low;close;volume`)
  and a space-separated timestamp the loader did not know; `qrconnect verify` reported 0 reference
  rows. `load_reference_csv` detects the missing header and reads the six columns positionally;
  `TIME_FORMATS` gains `%Y%m%d %H%M%S`; one regression test.
- Measured 2026-12-16 on the trading host against NT8's own export for MNQ 12-26 1m trade day
  2026-12-11: reference rows 1,380, dataset rows 1,380, matched 1,380 (100.0 %), best offset 0
  min, status PASS, `summary {}` (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §7).

### Fixed — the control centre chrome shows the applied theme/language and its table headers fit

- The WPF window footer read `en · Dark` while the window rendered German in Light because
  `MainWindow` initialised `_language`/`_theme` from the constants instead of what `App.OnStartup`
  applied. `ThemeResources.Apply` now records `CurrentTheme`/`CurrentLanguage`, the window reads
  them; measured on Windows after re-publish: footer `de · Light`.
- The `Exportstatus` column header clipped at the 1024×768 host resolution; column widths changed
  to Status `1.3*`, Quality `1.1*` — header fully visible. Evidence and the full QA run:
  `docs/ui/UI-07-QA-UND-UEBERGABE.md` (screenshots under `docs/ui/evidence/2026-12-16/`).

### Measured — first live NT8 history pull (2026-12-16, WP-04)

- On the trading host (`vmd210001`, NT8 8.1.9.3, add-on from `main` @ `c301cfe`), protocol 1
  pulled MNQ 12-26 for 2026-12-11: 1,380 minute rows, claimed/computed stream hash matched;
  data partitions and source CSV byte-identical over two runs; `qrconnect quotes` returned
  `FRESH` (2.4 s). Evidence: `docs/audit/WP-04-LIVE-PULL-2026-12-16.md`.
- The first run exposed two add-on findings — a complete session flagged `truncated` (exit 3
  `UNKNOWN`) and a recent day returning NT8's whole cached series (2,529 rows over three calendar
  days for 2026-12-15). Both are fixed in the entry above and re-measured in §6.

### Fixed — `qrconnect history --tz` is honored for the dataset day partitions

- `cmd_history` built its `ExportRequest` with `tz=None`, so a live pull always partitioned by UTC
  calendar days even though `--tz` is documented as the zone for day partitions and is already
  sent to the add-on. Found by the first live NT8 pull (2026-12-16): an MNQ exchange day landed in
  UTC-day partitions. One regression test drives a UTC-midnight-crossing stream with
  `--tz America/New_York` and asserts a single New York day partition. Note: partitions are
  calendar days in the given zone; a CME session's evening bars remain on the previous calendar
  date.

### Fixed — the session watchdog no longer tears down a draining session

- `ConnectorClient.cs`: the 45 s silence watchdog counted only received server messages. On
  2026-12-10 it aborted a session while 10,502 frames were queued and the sender was still
  moving frames (1,107 in 10 s), so the device reconnected and the server booked the old
  session as `superseded` (213 of 255 disconnects in the 24 h window). It now treats a
  successful `SendAsync` as liveness too — a dead peer still ends the session in the 15 s send
  limit — and reads both timestamps via `Volatile` instead of a plain cross-thread field.
  Verified: `netstandard2.0` build 0 errors, self-test 301 checks green. Since 2026-12-16 the
  build on the trading host (`main` @ `312d00f`, 0.7.1) carries the fix; live 24 h window to
  2026-12-17 15:30 UTC: 15 disconnects, 2 `superseded` (was 213 of 255 on 2026-12-11).

### Changed — documentation matches the merged state (measured 2026-12-16)

- `ROADMAP.md`, `docs/GAP-ASSESSMENT.md`, `docs/TEST-MATRIX.md` and `KNOWN_LIMITATIONS.md` no
  longer say "on a branch / awaiting approval": every `wp/*` branch is an ancestor of `main`
  (`13c8830`), the self-test is 301 checks (not 132/163), the Python suite is 711 tests on
  `main` @ `7dc1146` (not 709 on `integration/0.2`), and `v0.1.0` (`24cb008`) is tagged.
- `docs/NT8_ADDON_STATUS.md`: the reconnect section is replaced by the measured reason
  (`connector_audit` 24 h to 2026-12-11: 213 of 255 disconnects are `superseded` — the client's
  45 s silence watchdog reconnects while the old session is still registered; nginx
  `proxy_read_timeout` is 3600 s; the earlier "gateway logs no close reason" was wrong since
  2026-11-19; the five `kanal_weg: AttributeError` deaths are traced to `_konto_frame` on a
  `None` store result and fixed on QRIL branch `fix/connector-snapshot-store-guard`). The last
  24 h on 2026-12-16 show 9/9 sessions and no `superseded`.
- `docs/WINDOWS_ACCEPTANCE.md`: the runbook for the separate NT8 instance the product add-on
  needs (same assembly names as the internal connector on the trading host).

### Added — the add-on and the control centre are on `main`

The 0.2 line (`integration/0.2`, 104 commits) is merged into `main`. `main` now carries
`apps/nt8-addon`, `apps/control-center`, `apps/local-agent`, the job queue, the local API with
bearer token and SSE, the TypeScript SDK, the product site and the release bundle. The Python suite
grew from 86 to 711 tests; the C# self-test from 127 to 301 checks.

### Added — the add-on can report what the venue actually holds (NT8 package 4)

- **`acct.orders_snapshot`**: the full order book per account, at bind time and every 300 s, with
  `complete`/`error`, `taken_from`/`taken_to` and a `snapshot_id` that survives a late arrival.
  `exec.order_state` only reports changes; a lost message left an order `UNKNOWN` forever (99 in the
  live ledger). The snapshot is the fourth witness.
- **Loss accounting by kind**: `DroppedBars` / `DroppedBarVolume` on the client and a throttled
  device-log line. A dropped bar is a lost minute of volume; a dropped tick is a data point.
- **Buffer policy (rule 4a)**: a full spool evicts only frames the client marks as expendable
  (ticks, quotes). Bars, fills and account frames are written beyond capacity instead of being
  dropped; a new expendable frame is refused while a one-shot frame is in front. The old behaviour
  dropped 2.77 M frames without a single quote among them.
- **The net48 build error only Windows could find** (`DateTime` compared to `long`) is fixed, and
  the field carries the type the build needs.
- **Log rotation**: `C:\qril\connector.log` rolls at 8 MiB and keeps one predecessor. The file had
  reached 785 MB and was deleted at session end.

### Added — `docs/NT8_ADDON_STATUS.md`

What the add-on does, what was measured on the trading machine, and the four open items with the
numbers behind them (reconnect cadence, the system-closed trading gate, 99 `UNKNOWN` orders, the
operator-only NT8 login).

### Fixed — the net48 build, and labels that showed their resource key

- **The S9 wiring did not compile.** `ConnectOnStartupAllowed()` sat in `QrilConnectorAddOn` while
  the call site is in `QrilRuntime` (CS0103) — a one-line placement error that only the net48 build
  on the Windows host can find, and it found it. The helper now lives next to its caller; the build
  is 0 errors, both DLLs produced.
- **Facts pages showed resource keys instead of sentences** (`Connection.Agent`, `Trade.Files`).
  `FactRow` carries a key so a loader never has to know a language; the views now translate once,
  with the key as fallback. Found by looking at the running window, not by a test.

### Changed — the add-on no longer arms a connection behind the operator's back (S9)

- **`ConnectOnStartup` is opt-in.** The add-on used to set NinjaTrader's `ConnectOnStartup` to
  `true` on every start. That is a permanent change to the trading machine's own settings, so it now
  happens only when `C:\qril\connect.json` says `{"connect_on_startup": 1}`.
- The decision lives in `packages/core/AddonSwitches.cs` as a pure function — the add-on itself is
  net48 and cannot be compiled on this host, the switch logic can. Ten self-test checks cover both
  directions, including a broken file (falls back to the safe side: connection off, pipe on).
- `history_pipe` keeps its old default (on, only an explicit `0` disables it) and now reads through
  the same class, so the two switches cannot drift apart.

### Added — the trade-sync datasets are listed, and the throughput is measured

- **`GET /v1/executions`** lists every dataset that carries a trade-sync tree (`executions/`,
  `trades/`, `positions/`, `accounts/`) with per-tree file and row counts **read from its manifest**.
  The files existed since WP-12/05b; what was missing was a list, so the window could not show them.
  `GET /v1/datasets` now also states which trees a dataset carries.
- **The WPF Trade-sync page reads it** instead of a `NoticeView`, and says what it still cannot do:
  no live order or position read through the API, no sync from NinjaTrader.
- **Progress states a measured throughput** (`rows_per_second`, `elapsed_seconds`) next to
  `partitions / partitions_total`. Measured over the run that is happening — still no ETA, because a
  remaining time is a forecast and this tool does not print forecasts.

### Added — the product page asks for the report, without a script

- **`qrconnect site` writes a lead form** on the overview that posts to
  `POST /api/auth/waitlist/form` on the same origin. No JavaScript, no third-party asset — the page
  stays `default-src 'none'`; only `form-action` moves from `'none'` to `'self'`, because `'none'`
  blocked every form and the funnel had no way to accept an address.
- The honeypot is refused server-side (same answer to the bot, no record), and the error page names
  the rule instead of echoing what was typed.
- **Built, not deployed.** The endpoint lives on the QRIL line; `/opt/qril/operations/deploy-connect-site.sh`
  probes it first and refuses to copy a form whose target answers 404. Deploy order: app rollout, then
  the page.

### Fixed — a row written twice is one row, and the queue states its total

- **`counts.exported_rows` counts a row once per partition, not once per written file.** With two
  formats the manifest reported double the source — `source_rows` 300 beside `exported_rows` 600 in
  the same document. `counts.partitions` had the same defect: it counted files, so a CSV+Parquet run
  claimed twice as many partitions as it wrote.
- **Export progress carries an exact denominator.** After reading the source the export knows how
  many partitions it will write and states it (`partitions_total`) before the first write. `/ui/jobs`
  prints `written / total`, `describe()` gained the key, and the WPF window shows `2 / 3 (67 %)`
  instead of a bare count. Ticks state no total, so they keep a single number — no estimate is
  substituted for one.

### Added — the four areas that had no endpoint

- **`GET /v1/connections`** — status, reason, pipe and the add-on's `features`; `?required=` is
  answered as `missing`/`unconfirmed`. Without a pipe it is a state, not a 500.
- **`GET /v1/quotes?instrument=&contract=&max_age=`** — one snapshot with the agent's
  `FRESH`/`STALE`/`UNKNOWN`. A closed pipe is 503 with `quote: null`: no price is not a price of zero.
- **`GET /v1/diagnostics`** — the doctor's own lines, bounded resource figures, resolved config and
  recent events. The token appears as a path, never as a value.
- **`GET /v1/integrations/qril`** — the pairing record and its problems, offline.
- The WPF window uses them: Health renders the doctor's lines, QRIL the pairing record, and the quote
  monitor asks for one price on a button — no timer, because a snapshot must not look live.
- `API_MAP`, `openapi.json` and the routed handlers are checked against each other by
  `test_ui_audit.py`; the four paths are in all three.

### Added — UI-02: the native shell, and the nine states in one place

- **`apps/control-center/QRIL.Connect.Desktop`** — the WPF shell: connection bar (what this window
  is talking to), navigation rail with all eleven areas, work area, status bar (where the numbers
  came from). `app.manifest` declares Per-Monitor-V2 DPI, because 150 % on a second monitor is
  where a system-DPI-aware window goes blurry.
- **Six views with a source, five with a reason.** Dashboard, Historical, Integrity and Developer
  read the agent; Health and Settings show label/value rows each with its origin; the rest render a
  `NoticeView` that names what is missing instead of an empty table. A disabled button is an
  invitation to ask why; an empty grid reads as "no data". Neither is honest here.
- **Every number comes from the request that drew it.** No percentage, no ETA, no latency, no
  "Risk Limits Active": the mock-ups show all of them and the order forbids presenting them as
  facts (§3, §5, §8). A dataset that was never validated keeps its own column value, and the tiles
  show `—` rather than `0` when there is nothing to count.
- **`AgentClient` computes nothing.** Loopback HTTP plus bearer token only: no dataset file, no
  `qrconnect` subprocess, no add-on pipe. A non-loopback address is refused, the token goes into
  the `Authorization` header and nowhere else — the UI shows the token *file*, never the token.
- **`scripts/check-control-center.sh`** builds both projects and checks the generated dictionaries
  in one command: this is the evidence path on a host without a desktop session. `build.ps1`
  publishes on Windows and verifies the artefact exists rather than trusting the exit code.
- Measured here: both projects build with **0 warnings, 0 errors** (XAML markup-compile included)
  on Linux/.NET 8.0.426; three new tests keep the rail, the pages and the string keys in step.
  Running the window, DPI, screen reader and installer remain Windows work and are listed as open
  in `docs/ui/UI-02-NATIVE-SHELL.md` §5 — compiling is not starting.

### Added — UI-01: one token file, generated dictionaries, and a computed contrast floor


- **`design/tokens/qril-connect.tokens.json`** + **`design/i18n/strings.json`** are the only place a
  colour, a size or a sentence is written. `design/tools/gen_theme.py` writes five WPF dictionaries
  (`Tokens.Dark`, `Tokens.Light`, `Tokens.Common`, `Strings.en`, `Strings.de`) into
  `apps/control-center/QRIL.Connect.DesignSystem/Themes/`; `--check` fails on drift, so „generated"
  cannot decay into „generated once".
- **`QRIL.Connect.DesignSystem`** — WPF class library (`net8.0-windows`, `EnableWindowsTargeting`):
  0 errors, 0 warnings, XAML markup-compile included. `Themes/Controls.xaml` is hand-written and uses
  token keys only: text styles, `Card`/`Panel`/`Divider`/`Header.Bar`/`Status.Bar`, status pills
  (`Pill.Ok/Warn/Bad/Unknown/Offline/Info`), `Button.Primary/Secondary/Danger` with a token focus ring,
  `Nav.Item` (RadioButton, selection from `state.nav.selected.*`), `Input.Text` and `Grid.Base` for
  `DataGrid`. `ThemeResources.Apply(theme, language)` swaps palette and string pack at runtime.
- **The contrast test changed the palette before it shipped**, which is what it is for: `border.strong`
  was `#334155` — 1,69:1 on the card, invisible as a control boundary — now `#556A82` (3,15:1); and
  `unknown.onTint` did not exist in either palette, so an „Unknown" pill would have borrowed its
  neighbour's text colour. The design's `#2F80ED` also fails AA with white text (3,87:1), so the fill
  is `#1F6FEB` (4,63:1) and links use `#58A6FF` (6,94:1).
- 34 new tests (`tests/test_design_system.py`): both palettes complete and identically named, every
  declared pair above its floor (4.5:1 text, 3:1 boundary) in **both** themes, every status family with
  tint + text colour + glyph + word, both languages complete with no German left in the English
  default, no raw hex outside the generated dictionaries, every `StaticResource` resolving, and the
  committed XAML byte-identical to the generator output.

### Added — UI-00: the audit and the screen inventory the Windows shell is built on

- **`docs/ui/UI-00-AUDIT-IA.md`** — the deliverable the Windows-GUI order asks for **before** any
  implementation (§1: „Bevorzugter Technologiestack … als Architekturvorschlag vor Implementierung
  zu validieren"). It contains: the runtime decision measured rather than assumed, the screen
  inventory (ten §10.2 areas plus Limits, each with the path that actually answers it, its status
  and its gap), the nine-state model (Loading/Empty/Success/Warning/Error/Offline/Stale/Permission
  Denied/Unknown) with the trigger each state has in this codebase, the deviations from the three
  design mock-ups that the order itself demands (no „Datenqualität 100 %", no „Risk Limits Active"
  as evidence, no active New Order/Flatten, no live-feed claim), and the security-gate matrix for
  the order path.
- **WPF compiles on the development host** — measured with .NET SDK 8.0.426 and
  `EnableWindowsTargeting=true`: a `net8.0-windows`/`UseWPF` probe builds in 19.6 s with 0 errors.
  That is the evidence path for UI-01/UI-02 (XAML markup-compile included) without touching the
  trading host; running the app, DPI scaling, screen reader and the `net48` add-on build remain
  Windows-only and are reported as „not measured here", never as done.
- **Four screens have no endpoint** — the audit names them with the function that already exists
  behind the CLI (`connection.inspect`, `quotes`, `diagnostics`, `integrations.qril`) so the
  follow-up work is „expose what is there", not a second implementation. Recorded, not silently
  worked around: a client that reads files or shells out to the CLI would be a second truth.
- `tests/test_ui_audit.py` (8 tests) keeps the document from rotting: every page in `ui.NAV` must
  appear in the inventory, every `/v1` path it cites must exist (except in the two sections that
  name the known gaps on purpose), all nine states must be named, and the order area must stay
  documented as blocked.

### Fixed — the API map advertised a path the server does not answer

- **`API_MAP`** (`api.py`) named `/v1/datasets/{name}/quality` and `/v1/jobs/{id}`; the handler
  answers `/v1/quality/{name}` and `/v1/jobs/{job_id}`. The map is what `/ui/api` — the Developer
  Center — prints as *the* endpoint list, so anyone following it called a 404 and blamed the agent.
  The comment above it claimed „a test keeps the two from drifting apart"; no such test existed.
  Now the map matches `openapi.json` in both directions and a test fails when either side drifts.

### Added — the installer-free path and the launcher (§11, §10 launcher)

- **`qrconnect agent`** (`qril_connect/agent.py`) — the same server as `serve`, started the way a
  shortcut starts it: the roots come from the effective configuration (argument > environment >
  file > `<state>/datasets`, and the source of the dataset root is printed), one single-use pairing
  URL is printed and opened in the default browser, and whatever it started is shut down when it
  returns. A port that is already in use is **reported** (exit 1) instead of reused — another
  process's pairing code expired with that process, so a URL borrowed from it would be a dead page
  that looks alive. A host without a browser is a note, not a failure: the URL stays in the output.
  `SIGINT` and `SIGTERM` become one stop event, so closing a window closes the socket and writes
  `agent.stopped` — a log whose last line is "started" looks like a crash, and before this it was
  one.
- **`apps/local-agent/main.py` + `qril-connect-agent.spec`** — the PyInstaller recipe for one
  executable carrying Python, pyarrow and the package data (calendar templates, `openapi.json`).
  Started with no arguments — what double-clicking does — it runs `agent`; an agent flag as first
  argument is treated the same way; every other subcommand passes through, so one binary answers
  the whole CLI. `console=True` because a pairing URL that expires in 120 s has to be visible;
  `upx=False` because an executable antivirus products flag is not an easier install.
- **`apps/control-center/launcher.sh` / `launcher.cmd`** — the double-clickable target, forwarding
  to `qrconnect agent` and nothing else (a wrapper that parsed arguments would eventually disagree
  with the CLI, and the symptom would be two ports or a dead URL); `pause` on failure so an error
  stays readable in a window that is about to close.
- **`address_of` and `print_auth` moved from `cli.py` to `api.py`**: `serve`, `mock` and `agent` now
  share one token report, and it flushes — behind a pipe the last lines used to sit in a buffer
  while the URL above expired unseen.
- **Measured, Linux**: the frozen binary is 94.7 MB, answers `version`/`doctor`, lists the shipped
  calendar templates (package data present), exports and validates a demo dataset (pyarrow present),
  and serves the control centre — pairing 303 + `HttpOnly` cookie, a second use of the same URL 401,
  `/ui` 200 with the cookie, port free again after the agent exits. Windows `.exe`, code signing
  and the shortcut are produced by the new CI `executable` job (ubuntu + windows) and have **not**
  run on a licensed host; `KNOWN_LIMITATIONS.md` says exactly that.
- Evidence: 576 tests (18 new: `tests/test_agent.py`, `tests/test_launcher.py`), mypy `--strict`
  43 modules 0 errors, ruff green, coverage 90.22 % (gate 85 %), both contract gates green, wheel
  contains `qril_connect/agent.py` and both calendar templates.

### Added — §17 and §5/§24 inventories, and one more critical case

- **`docs/TEST-MATRIX.md`** — the inventory §17 asks for and no work-package report carries:
  13 test levels, 16 critical cases, 9 release gates, each row naming the test, the command or the
  reason it is open. Two tests keep it honest: every `tests/…::test_…` it names must resolve
  (`test_the_test_matrix_names_only_tests_that_exist`), and the three sections must keep the plan's
  counts (13/16/9).
- **`test_a_full_disk_leaves_a_partial_manifest`** closes §17.2 "disk full" on the write path:
  `ENOSPC` injected at the first partition leaves `PARTIAL`, the files that exist are listed, and no
  quality report claims the dataset was judged. The pre-flight check was already covered.
- **`docs/GAP-ASSESSMENT.md`** now carries §5 (data integrity: what each mandatory field maps to,
  and the one deliberate deviation — `validation_state` is dataset-level, not a per-row column) and
  §24 (the ten strategic decisions, each with its state). These paragraphs were previously reported
  nowhere.

### Changed — §12: the repository layout, adapted and documented

- **The Python package is organised by capability**: `qril_connect.exporters` (`export`, `tick`,
  `sorter`), `qril_connect.validators` (`quality`, `rules`, `report`), `qril_connect.control_center`
  (`ui`) and `qril_connect.integrations` (`qril`). Import paths changed accordingly
  (`qril_connect.export` → `qril_connect.exporters.export`); nothing was published yet, so this is a
  one-time rename rather than a break. Each subpackage has a docstring saying which side of the
  read/write line it is on — an exporter writes, a validator reads and grades, and no validator can
  repair what it found.
- **The mapping to master plan §12 is written down** in `ARCHITECTURE.md`, including the one
  deliberate deviation: `packages/exporters`, `packages/validators` and `integrations/qril` are
  subpackages of the single Python distribution, not separate top-level packages — they ship as one
  wheel, and a validator that is installed separately from the exporter it judges is a version
  matrix nobody asked for. §12 says the structure is conceptual and to be adapted after the audit;
  this is that adaptation, with the reason, instead of four empty directories.
- **`apps/control-center/README.md`** states what the launcher has to do and that it is not
  written; the roadmap lists it as open. The pages themselves already exist and are tested.
- **`dependencies` job in CI**: `pip-audit` over exactly the declared runtime dependencies
  (`pyproject.toml` `[project] dependencies`, read with `tomllib`), not over the dev tooling — a
  CVE in a linter is a nuisance, a CVE in the parquet writer sits in the data path.
- **`.github/workflows/release.yml`**: a `v*` tag runs the same gates as CI, builds wheel, sdist
  and the download bundle, verifies the bundle's required members, installs the wheel into a clean
  venv and runs `qrconnect version`/`doctor`, and opens a **draft** GitHub Release with artefacts
  and checksums. Publishing it — and PyPI/npm at all — stays a manual, gated step (Rule 8).
- No behaviour change: 558 tests, mypy `--strict` 42 modules 0 errors, ruff green, both contract
  gates green, coverage 89.96 % (gate 85 %), wheel contains all four subpackages.

### Added — the streaming export: a bounded sort, and the same bytes

- **`packages/sdk-python/src/qril_connect/sorter.py`** — an external sort for bars. The exporter
  used to hold every bar before writing anything (~0.6 KB per bar, 310 MB at 500k rows, growing
  with the source); it now buffers a bounded number of bars (`sort_buffer_rows`, default 200 000,
  `--buffer-rows` on the benchmark), writes sorted *runs* to disk, and merges them.
- **The export reads the source once and writes partitions as the stream crosses a day boundary**,
  so at most one partition is ever in memory. The manifest is still written before the first data
  file, and `PARTIAL` still appears when a run is interrupted.
- **Measured, same input, same machine** (`/usr/bin/time -v`, one process): 500 000 rows
  314 MB → **171 MB**, 29.2 s → 28.4 s; 1 000 000 rows 561 MB → **171 MB**, 39.8 s → 50.1 s.
  The peak no longer follows the row count. All 1 283 partition hashes are unchanged
  (`75773e3d…`), and a test asserts that the spilled and the in-memory path write identical bytes.
- **Nothing left behind**: run files live in `<dataset>/_sort-…`, removed in a `finally`
  (including on `Ctrl-C`), and a directory a killed run left behind is cleaned up by the next
  export of that dataset. The manifest mentions the external sort only when it actually happened.
- 8 new tests (555 at this ref), including byte-equality between both paths, exact round-trip of
  awkward prices (`0.1 + 0.2`, `-0.0`, `1e-9`), duplicate preservation, and the stale-directory
  cleanup.
### Added — OB-07 rest: the order policy, a dry run, and a flatten that the guard also guards

- **The policy file is now a thing** (`packages/data-contracts/policies/order-policy.example.json`,
  `qrconnect guard show|write`, `/ui/orders`): a declared key set (`schema`, `enabled`, `dry_run`,
  `sim_only`, `allowed_accounts`, `max_quantity`, `max_notional`, `max_orders_per_minute`),
  type- and range-checked, unknown keys refused. It lives with the agent, not the add-on — the
  add-on only reads it, so arming the order path is one deliberate act in one place, with a path,
  a checksum and a diff. `write` changes only the values you name and puts the file at mode 0600.
  The example file is the **shared fixture**: the Python writer produces those exact bytes and the
  .NET self-test parses them, so the two languages cannot drift apart.
- **Fail-closed, twice**: no file, an unreadable file, an unknown key, a wrong type or
  `enabled` without an account all resolve to `OrderGuardPolicy.FailClosed()` — orders disabled
  *and* no account to send to. `enabled` without `allowed_accounts` is reported as a
  configuration error instead of a guard that quietly refuses everything.
- **`dry_run` is a second lock, on by default** (`GuardCode.DryRun`): the guard judges and the log
  records what *would* have been sent, but `Allowed` stays false, so no host can send. The dry run
  registers no `client_order_id` and consumes no rate-limit slot — it did not send, so it must not
  block the real order that follows. `OrderDecision.WouldSend` names the distinction instead of
  blurring it.
- **A policy reload keeps the guard**: `OrderGuard.UpdatePolicy` swaps the limits into the *same*
  instance, so the identifier ledger and the kill switch survive. `OrderPolicyWatcher` re-reads the
  file only when it changed (one `stat` per order, not per tick), and a deleted file counts as a
  change. A reload never lifts a halt — only `Resume()` does.
- **`OrderGateway`**: check, then send through a delegate, and be honest about the gap between the
  two. A host that refuses an order (or throws) answers `GuardCode.HostRefused`, the audit trail
  gets the line, and nothing is reported as sent. A gateway with no sender does not pretend.
- **Local flatten (audit S8)**: `PlanFlatten` cancels the working orders first, then closes each
  position with one market order in the opposite direction — each of them through the guard.
  Identifier from the content (`flatten-<account>-<instrument>-<qty>-<n>`), not from the clock, so
  a second click on an unchanged position is a duplicate instead of a second close. A position
  above `max_quantity` is **refused and named**, never silently split. The plan uses
  `OrderGuard.Preview` (judges, books nothing); execution goes through `Submit`, so a plan is not
  a permission.
- `/ui/orders` now shows the policy the guard would apply and the verdict (`orders DISABLED` /
  `DRY-RUN` / `ARMED` / `REFUSED`) instead of "nothing on this page" — state, still no button.
- **This branch is not merged** (Rule 6: order execution needs approval): 31 new Python tests
  (578 in the suite) and 79 new self-test checks (**255** green on Linux), plus the
  `net48` build of the add-on wiring, which is unverified here and stays on the open list.

### Added — OB-09 rest: examples that run, and a client that pages

- **`examples/`** — five working examples, executed by the test suite rather than stored:
  `python/read_dataset.py` (manifest as index, day grouping from the timestamp, not the file
  name), `python/import_own_csv.py` (map a foreign CSV through the library; refuses to guess a
  timezone and refuses a missing column by name), `python/api_client.py` (urllib: bearer header,
  paging on `next_after`, error answers read as answers), `notebooks/quickstart.ipynb` (pandas
  optional, quality report as a file) and `typescript/read_ticks.mjs`. `tests/test_examples.py`
  runs them in a subprocess against a live server, and checks that every link in
  `examples/README.md` resolves.
- **A TypeScript/JavaScript client** (`packages/sdk-typescript/src/client.js` + `client.d.ts`):
  dependency-free, runs wherever `fetch` exists. Typed methods for `/v1/health`, datasets,
  manifest, quality, ticks, jobs; `iterateTicks()` pages by `next_after` and stops on
  `has_more: false`; `events()` parses `text/event-stream` across chunk boundaries. The token
  travels in the `Authorization` header only, a base URL that is neither `https` nor loopback
  `http` is refused, and a page whose cursor does not advance throws `CURSOR_STALLED` instead of
  looping. `scripts/check-client.mjs` proves paths against `openapi.json`, declarations against
  the runtime, and behaviour against a stubbed fetch — 12 checks, in CI next to the contract gate.
- 10 new tests (547 in the suite). Nothing in these examples needs NinjaTrader, a broker or a
  network: they run on `qrconnect demo`.

### Added — OB-10 rest: an event log, measured resources, a checked configuration

- **An event log** (`qrconnect logs`, `/ui/logs`): JSON lines, one event per line with its fields.
  Redaction happens **when the line is written**, not when it is read — the API token, the home
  directory and the configured roots are replaced before the bytes reach the disk, and a field
  whose *name* sounds like a secret (`token`, `password`, `credential`, `account_number`, …) is
  dropped without looking at its value. Rotation is by size with a fixed number of files: an
  unbounded log on a trading host fills the disk and takes the trading with it. A line cut off by
  a killed process is counted as `malformed`, never a reason to refuse the rest.
  The log carries counts, not data: `export.finished` records how many rows were written, never
  which ones, and no price is ever logged.
- **Measured resources** (`qrconnect resources`, section on `/ui/diagnostics`): resident memory now
  and peak, CPU user/system, threads, open files — read from `procfs`/`getrusage` on POSIX and
  `psapi`/`GetProcessTimes` on Windows, with the mechanism named on the page. Disk usage is a
  bounded walk (file cap and deadline) that says **"at least"** when it stopped early, and export
  statistics come from the manifests. A value without a source stays `—` with the reason next to
  it; nothing is estimated to fill a tile.
- **A configuration file that is validated** (`qrconnect config`, `/ui/settings`,
  `~/.local/state/qril-connect/config.json`): a declared key set (`dataset_root`, `state_dir`,
  `log_level`, `log_keep`, `api_port`, `addon_pipe`), type- and range-checked, **unknown keys are
  errors** rather than silently ignored, and every effective value names its source (argument >
  environment > file > default). `qrconnect serve` now takes its port, pipe and state root from it.
- **The support bundle carries the three new members** — `config.json` (effective values and
  problems), `resources.json` (deterministic digest: dataset bytes, file counts, export
  statistics) and `logs.json` (level/event counts plus the last error) — and stays byte-identical
  for the same state: no clock, no process measurement, and the bundle excludes the file it is
  writing, so it cannot measure itself.
- **Fixed: the one form on `/ui/quotes` could not be submitted.** The CSP said
  `form-action 'none'`, which blocks a GET form to the same origin as well; it is now
  `form-action 'self'` and the submission is verified in a real browser.
- 53 new tests (537 in the suite), `mypy --strict` 0 errors over 37 modules, `ruff` green. The
  pre-existing findings this package touched are closed with it: `APIServer.pipe_name` is a
  declared attribute instead of a runtime `setattr`, and five ruff items (two import blocks, an
  unused import, an ambiguous multiplication sign in a comment) are gone.

### Added — the control centre has the areas that have a source (WP-14, §10.2)

- **Twelve areas in the navigation, one per master plan §10.2**, and each one is a page rather
  than a missing link: Overview, Connections, Historical data, Integrity, Quotes, Orders & risk,
  API & developer, QRIL, Jobs, Diagnostics, Settings, Limits.
- **Connections** reads the greeting through `qrconnect addon`'s code path and shows product,
  versions, protocol and capabilities, with a 2 s budget — a page that waits 30 s on a pipe is not
  a page. It names what it cannot see (NT8 installations on disk, accounts, heartbeat history)
  instead of rendering an empty table.
- **Integrity** lists every dataset with the verdict its last validation wrote, its cell counts and
  the three most frequent codes. It reads reports; it does not re-validate on a page view.
- **Quotes** asks the add-on for one snapshot when you submit the form (GET, no JavaScript) and
  prints price, age and verdict — or the refusal, never a stale number.
- **Trades & executions** per dataset: manifest counts plus the two trees, native fills kept apart
  from derived round-trips; a bar dataset says "no file in this tree" rather than showing zeros.
- **Contracts & rollover** per dataset from the same `roll_plan` the derivation uses, and
  **Diagnostics**, **Settings**, **API & developer** and **QRIL** render what already exists
  (`doctor_lines`, effective paths, the endpoint map, the pairing status). **Orders & risk** says
  in one paragraph why it is empty, because a disabled button is an invitation to ask why.
- Server-rendered, no external asset, no JavaScript, every value `html.escape`d — including the
  dataset name on the two new sub-pages, tested with `<img src=x onerror=…>`. 6 new tests, 484 in
  the suite.

### Added — one command answers "is the add-on there, and what can it do" (OB-01)

- **`qrconnect addon --pipe qril-connect [--require history,quotes]`** connects, reads the greeting
  and reports product, add-on version, NT8 version, protocol and capabilities. Before this, the
  first sign of an old add-on was a failure in the middle of an export.
- **Three outcomes, three exit codes, because they are three problems.** Not connected (1) is an
  installation question and the message names what to check; incompatible (2) is a version question
  (a protocol this agent does not read, or a capability that was required and is absent);
  unconfirmed (3) is an add-on that predates the capability list — "I cannot confirm this" instead
  of a guess.
- **The greeting now carries `features`** (`["history"]`, `["history","quotes"]`), written by the
  add-on from what that build actually offers — not from what it would like to offer. The field is
  additive: an older add-on omits it and stays readable. A capability this agent does not know
  (`orders`) is kept in the report and marked as newer, never treated as an error.
- 15 tests in `test_connection.py`, two more self-test checks, and both frame-check scripts now
  assert the capability list on the wire (`scripts/check_history_frames.py`, `check_quote_frames.py`).

### Added — a price you can judge instead of a stream you have to trust (OB-06)

- **`qrconnect quotes --pipe qril-connect --instrument ES --contract "ES 12-26"`** asks the add-on
  for one snapshot and prints it with a verdict. There is no stream, on purpose: master plan §24.4
  forbids calling the NT8 delivery path "live", and `KNOWN_LIMITATIONS.md` says the same sentence.
- **The verdict is the product.** `FRESH`, `STALE`, `UNKNOWN` — with the number that decided it —
  and they are exit codes (0/2/3), like every other judgement in this tool. The age is computed from
  the two stamps that come off the wire (`last_utc_us` = when the price happened, `taken_utc_us` =
  when the add-on read it), never from the reader's clock: a verdict that changes with the machine
  that reads it is not a verdict. A price stamped *after* the snapshot that carries it is `UNKNOWN`,
  not `FRESH`.
- **What the provider does not report stays absent.** Bid and ask are omitted from the frame and
  named on screen as "not reported"; `0` would be the claim that the provider priced at zero. A
  provider without a depth feed gets no invented book.
- **`quote.request` / `quote.snapshot` / `quote.done`** run on the *same* pipe as history — one
  connection, one greeting, one answer — and an add-on without a quote source answers
  `hist.error NOT_SUPPORTED` instead of staying silent. A closed pipe is never an answer; a second
  snapshot for one request and a `quote.done` that counts two are refused.
- **The add-on side** is `packages/core/QuotePipe.cs` (`QuoteWire`, `IQuoteSource`, dispatch in
  `AddonServer`) plus `apps/nt8-addon/Nt8QuoteSource.cs` over `BarsRequest` (tick period, newest
  bar, its own timestamp). 23 tests in `test_quotes.py`, 11 new self-test checks (174 total),
  `net48` build 0 errors on the reference host, and `scripts/check_quote_frames.py` feeds the frames
  C# writes into the agent's own `quotes.snapshot()`.

### Added — the history pipe has its second implementation, and both agree on the bytes (WP-04)

- **`packages/core/HistoryPipe.cs`** is the add-on side of protocol 1: greeting, one
  `hist.request`, `hist.block` frames with a contiguous `seq`, `hist.done` with block and row
  counts plus the stream hash, and `hist.error` with a named code. Blocks split on
  `max_rows_per_block` **and** on bytes (half of the 4 MiB frame cap), because a block that only
  respects the row count is a memory bug on the agent side. Unknown kind, non-ISO dates, a wrong
  frame type and an empty source are refused by name — a closed pipe is never an ending.
- **`HistoryPipeHost`** serves `\\.\pipe\qril-connect` from a background thread, one connection at
  a time. No port, no firewall rule, nothing to misconfigure (master plan §9.1).
- **`apps/nt8-addon/Nt8HistorySource.cs`** is the part that needs NinjaTrader: minute and day
  series in one `BarsRequest` per window, 1-tick series day by day (a 30-day tick request loads
  millions of bars into the platform's callback thread). Prices leave as **decimal strings** —
  there is no code path that puts a JSON float on the wire. `truncated` is measured at the edges:
  if the first row starts after the requested day, or the last ends before it, the platform held
  less than was asked for and the pull says so instead of presenting a short series as complete.
- **The add-on starts the pipe on `State.Active` regardless of `C:\qril\connector.json`.** Before
  this, an installation without that file stayed passive and there was no way to ask for history
  at all. It is switched off only by an explicit `{"history_pipe": 0}` in `C:\qril\connect.json`.
- **Proof without a trading host, in two directions.** `tests/selftest/HistoryPipeChecks.cs` (31
  checks, self-test now 163) drives the real server over a duplex stream and compares the stream
  hash against a value the **Python** side computed over the same three rows
  (`0f175c16…`) — if the hashes match, both implementations mean the same bytes.
  `scripts/check_history_frames.py` goes the other way: it feeds the frames the C# side wrote into
  the agent's own `HistoryStream`, which verifies sequence, counts and hash.
- Verified on the reference Windows host: `QrilConnector.Nt8.csproj` builds against NT8 8.1.8.4
  with **0 errors**, and the self-test is green there as well. **Not** verified: a live
  `BarsRequest` pull — that needs the add-on installed inside NinjaTrader, and no test here can
  stand in for it. `KNOWN_LIMITATIONS.md` says so in the same words.

### Added — the API answers the two questions it could not: "what ticks?" and "what changed?" (WP-07 / OB-08)

- **`GET /v1/datasets/{name}/ticks?limit=&after=&contract=`** pages a tick dataset in time order.
  `after` is a UTC-microsecond stamp and exclusive, so paging is reproducible; a client that pages
  on `count` alone repeats rows on ties. Partitions are grouped by their own day and a day before
  `after` is skipped from its file name without being opened — one day is held in memory at a
  time, which is the honest limit of a paging endpoint. A bar dataset answers 404 with the reason
  (`this dataset holds no ticks`), never an empty page that looks like an outage.
- **`GET /v1/events`** is a `text/event-stream`: `hello` carries the current job count, then one
  `job` event per job whose state differs from what the stream last saw. It is deliberately not a
  file watcher — the queue is the only thing in this tool whose state changes while it runs. A
  finite stream (`max_events`) closes with EOF instead of leaving the client waiting.
- Both sit behind the same bearer token/cookie as every other path; without credentials they are
  401 before routing, so an unauthenticated caller still cannot learn that they exist.
- OpenAPI 3.1 declares both paths with every parameter, default and bound; the tests call the
  defaults (`limit`, `after`) instead of only asserting that a route exists. 26 tests in
  `test_api.py`, 440 in the suite on this branch, `mypy --strict` clean over 32 modules, coverage 90 %.

### Added — positions and accounts as exports, so "trade sync" is no longer only fills (WP-12 / OB-05)

- **`qrconnect positions`** writes a broker position snapshot as a dataset: `positions/<account>/<day>.parquet`,
  manifest with SHA-256, quality report — the same auditable unit as every other export.
- **`qrconnect accounts`** does the same for account snapshots (cash, realized/unrealized P&L, buying
  power, margin, equity, commission today). Both take the broker's own CSV, folded
  punctuation-insensitively, because `Fill Price`, `fill_price` and `FILLPRICE` are one column.
- **Nothing is derived and nothing is repaired.** A position rebuilt from fills belongs in `trades/`;
  a row whose reported direction contradicts the sign of its quantity is written as it came and the
  export is `FAIL` (`POSITION_SIGN_CONFLICT`) — the schema keeps both fields so the disagreement can
  be seen rather than resolved by preference.
- **A refused row is fatal, not silent.** A position without a required field would vanish from the
  export, so it is counted and named (`SNAPSHOT_ROW_REJECTED`); a refused export is safer than a
  quietly incomplete one.
- **Zero is not a stand-in.** A measure the provider does not report stays absent, an empty cell
  stays `null`, and `0` means the provider reported zero — the difference between "no buying power
  reported" and "buying power is zero" decides whether a file is usable.
- **A timestamp without a zone is refused** (`--tz` names the zone), never read as UTC.
- `completeness` is `unverified` and printed as such: whether the file holds *every* open position can
  only be judged against the broker. The verdict `PASS` covers internal consistency.
- Ruleset `1.2.0` adds eight codes (`SNAPSHOT_ROW_REJECTED`, `SNAPSHOT_IN_FUTURE`, `SNAPSHOT_DUPLICATE`,
  `POSITION_DUPLICATE_SNAPSHOT`, `POSITION_SIGN_CONFLICT`, `POSITION_FLAT_WITH_PRICE`,
  `ACCOUNT_VALUES_EMPTY`, `ACCOUNT_MODE_UNKNOWN`); the registry test now covers `snapshots.py` in both
  directions. 16 tests; the suite is 434 after merging `integration/0.2`, `mypy --strict` clean over
  32 modules, `ruff` clean, coverage 90 %.

### Changed — the validator streams, so memory no longer follows the row count

- **`qrconnect validate` reads one partition at a time** (`io_parquet.iter_bars_parquet_dir`) and
  keeps per contract only what a verdict needs: for each session a row count and the first and last
  timestamp, for each day outside the calendar the same. A decade of ticks has ~2,500 days per
  contract; it does not have to fit in RAM.
- **Measured on one fixed input** (same CSV checksum `94532d8d…`, same first-partition hash
  `68b044a3…` before and after): 150,000 bars validate at **89.4 MB instead of 245.2 MB** (−64 %)
  and in 4.8 s instead of 6.5 s. At 500,000 bars the validator peaks at **92.6 MB** — the same
  number as at 150,000, which is the point.
- **The export folds its partitions while writing them** instead of building a second in-memory
  copy of the rows for the report: 150,000 bars **140.4 MB instead of 218.5 MB** (−36 %) and 5.8 s
  instead of 9.7 s; 500,000 bars 309.9 MB instead of 636 MB (`BENCHMARK.md` has the table).
  The exporter never reads back what it just wrote, and the report it writes is byte-identical to
  the one `qrconnect validate` produces on the same dataset.
- **Equivalence is a test, not a claim.** `tests/test_streaming_validate.py` compares the streamed
  report with the report from rows in memory and requires them to be equal; six golden reports
  (demo with/without calendar, a 385-day synthetic dataset with the RTH and ETH templates) were
  diffed before and after the change and are identical apart from `generated_at`.
- **What stayed local:** duplicate detection runs per partition. A duplicated row is a duplicated
  row in the same file, because the layout is contract by day; a duplicated *file* still shows up
  as doubled coverage, and `KNOWN_LIMITATIONS.md` says so in one sentence instead of implying a
  global dedupe.
- 40 new/returned tests in the streaming path, the suite is 417, `mypy --strict` clean over 31
  modules, `ruff` clean.

### Fixed — `qrconnect types --check` no longer fails depending on where you stand

- The repository root defaulted to the current directory, so running the gate from
  `packages/sdk-python` resolved `packages/sdk-python/src/…` a second time and reported both
  bindings missing while they sat in the tree — a false red that reads like stale code. `--root`
  now defaults to the checkout the schemas were found in, with the current directory as the
  fallback for a `--schemas` path that is not this layout. One test pins it (`--check` from a
  subdirectory exits 0).

### Added — the contracts now have typed bindings, generated, in two languages (WP-03)

- **`qrconnect types`** writes `qril_connect/contracts.py` and `packages/sdk-typescript/src/contracts.ts`
  from the thirteen JSON Schemas — the gap the assessment left open under §8 ("a consumer still
  hand-writes the mapping from schema to code"). A hand-written second copy of a contract drifts;
  this one cannot, because **`qrconnect types --check` is a gate**: a schema change that was not
  regenerated exits 1 and names the stale file.
- **Required means required.** Each Python record is a `TypedDict` whose required keys come from the
  schema's `required` list, and TypeScript marks the same fields without `?`. `null` survives:
  a `["string", "null"]` field becomes `str | None` / `string | null`, so "reported as absent" is
  not silently merged with "not sent".
- **Enums are closed literals** and `schema_version` is a `Literal["1.0.0"]`, so a value the contract
  does not know cannot compile. Nested objects get their own declaration (`SessionSegmentsItem`),
  not `Any`.
- **Deterministic by construction**: no timestamp, no absolute path, schemas sorted, properties in
  schema order — two runs are byte-identical, which is what makes the check meaningful.
- **Two independent checks, not one trusted check:** the Python side compares the generated file
  with a fresh generation, and `packages/sdk-typescript/scripts/check.mjs` re-derives required-ness
  from the schemas in plain Node, without a toolchain.
- 40 tests; the suite is 414. Coverage 90,07 % (gate 85 %), `mypy --strict` clean over 31 modules,
  `ruff` clean including the generated file (a generator whose output the linter rejects is not
  finished).

### Added — the agent half of the NT8 history bridge (WP-04, protocol 1)

- **`qrconnect history --pipe NAME --instrument ES --contract "ES 12-26" --start … --end …`**
  pulls history from the add-on over the named pipe and exports it in one step — no CSV export by
  hand. `--out DIR` writes the dataset (the received rows are kept under `source/`), without `--out`
  the pull only measures.
- **The protocol is written down and enforced before the add-on exists** (`history.py`): one JSON
  object per line, the add-on greets with `hello` (protocol/agent/NT8 version), `seq` contiguous from
  zero, `hist.done` as the only successful ending, `hist.error` with a named code, a 4 MiB frame cap
  and a requested row cap per block.
- **Two independent integrity checks.** Blocks that do not match the announced counts stop the pull,
  and the agent computes a hash over the canonical rows and compares it with `rows_sha256` from
  `hist.done` — a stream that changed on the way is refused instead of exported.
- **`truncated` is carried into the verdict:** a pull where NT8 delivered less than was asked for
  ends `UNKNOWN` (exit 3), never `PASS`.
- **Prices stay decimal strings on the wire.** A JSON number in a price field is refused, as on the
  order path.
- 35 tests against a stand-in add-on, including the unix-socket transport on POSIX; coverage of
  `history.py` is 90 %, the whole suite is 374.
- Not proven here: the C# half — `BarsRequest` needs a licensed Windows host. `KNOWN_LIMITATIONS.md`
  says so in one sentence instead of the changelog claiming a feature.

### Fixed — the lint gate is green again, and a lint verdict cannot drift (CI)

- **`ruff` is pinned (`==0.17.6`) and the rule set is written down** in
  `[tool.ruff.lint] select`. It used to run with whatever the resolver picked, and ruff's
  default selection widened underneath the project: 38 style items appeared on `main` in files
  nobody had touched, so the lint job could not be green and a real regression would have hidden
  in the noise.
- **The pylint thresholds (`PL`) are deliberately not selected** — they count statements and
  branches, which the CLI dispatch and the calendar rules exceed by design.
- 44 items cleaned on `integration/0.2` (import order, `collections.abc`, `dict()` literals,
  `zip(..., strict=False)` where the lengths are equal by construction). No behaviour change:
  339 tests green, `mypy --strict` clean, coverage 89 %.
- `ruff check packages/sdk-python` → `All checks passed!`

### Added — roll plan before a continuous series exists (WP-13, second part)

- **`qrconnect roll-plan DIR [--rule volume|calendar] [--roll-days N] [--contracts FILE] [--json F]`**
  prints the contract table (bars, sessions, first/last day, volume) and every roll the rule would
  make, with the evidence in the line: `volume: MNQ 03-27 16305 > MNQ 12-26 15199`. It writes
  nothing and adjusts no price.
- The plan and the series cannot disagree: both call the same two rule functions, and a test
  compares `roll_plan(...)["rolls"]` with the manifest of `continuous` on the same input.
- 3 tests.

### Added — packaging and a verified quickstart (WP-10, publication still gated)

- **Wheel and sdist build without warnings** and install into a clean venv: `license = "Apache-2.0"`
  plus `license-files` replaces the deprecated license classifier, and `LICENSE` ships in the
  wheel (`dist-info/licenses/LICENSE`). Built artefacts: 33 files, 101 KB wheel.
- **The trading-hours templates ship inside the package** (`qril_connect/templates/calendars/`), so
  `qrconnect calendar cme-equity-index-rth-2026` works offline from an installed wheel. The
  authoritative copy stays in `packages/data-contracts/calendars/`; a hash test fails if the two
  drift.
- **`qrconnect calendar --list`** names the shipped templates; a bare template name resolves to the
  packaged file, a path still wins when it exists.
- `read_bars_parquet_dir` / `read_bars_parquet` accept a plain string as well as a `Path` — the
  first function a new user calls should not require importing `pathlib`.
- **`docs/QUICKSTART.md`**: install → demo → read in Python → export a NinjaTrader CSV → depth →
  queue → serve/UI → MCP, with the exit codes and the limits. Every command in it was run from the
  installed wheel in a clean venv (demo 4 s, `validate demo/clean` → PASS, exit 0).
- Publication to PyPI remains gated (Rule 8); the artefact and the install path are verified, the
  upload is not performed.
### Added — a release process and a content plan that are checked like code (WP-18)

- **`docs/RELEASE-PROCESS.md`** writes down how this repository cuts a release: version rule
  (`RULESET_VERSION` minor/major), changelog, the smoke commands, the artefacts, the user-side
  verification, tagging, and rollback. A test parses every `qrconnect …` in that document and refuses
  an unknown command — a process that points at a command the tool does not have is worse than none.
- **`docs/CONTENT-PLAN.md`** names ten articles, each answering a question a NinjaTrader user
  actually searches, and each allowed to cite only claim ids that exist in `website/claims.json`.
  A test enforces that mapping, so an article cannot promise a capability the site cannot prove.
- Both documents state what is deliberately not written: anything needing a feature this release
  does not have appears only as `planned` with no evidence.
- 2 tests. Suite 332 → 334.

### Added — the public site is generated from claims, not from prose (WP-17)

- **`qrconnect site --out DIR [--check]`** builds five self-contained pages (overview, features,
  download, limitations, roadmap) from the repository. The stylesheet is the control centre's, so
  dark and light mode behave the same; no script, no font, no CDN, no telemetry, inline CSP.
- **A shipped claim without evidence stops the build.** `website/claims.json` binds every public
  statement to a test (`file.py::test_name` — the file must exist and define that test) or to a
  command a reader can run (`qrconnect …`). A `planned` claim must carry **no** evidence, so a
  roadmap item cannot dress itself as shipped; a duplicate or unknown status stops the build too.
- **The failure message names the claim**, not just a line number: "the site was not built; these
  claims have no evidence: …".
- Deterministic output: no build timestamp, fixed page set; two builds produce identical bytes, and
  a test compares them.
- The claims gate is a CI step (`qrconnect site --check --root .`) next to lint, types and the
  coverage gate — so an unsupported sentence cannot reach the published site.
- 14 tests. Suite 318 → 332.
- Open, and named on the page: screenshots, the 60–90 s product video, the interactive demo and the
  real download link need a published release.

### Added — the optional QRIL connection, local half (WP-16)

- **Nothing is on by default.** A fresh install has no endpoint, no token and no request; the only
  commands that could ever talk to a QRIL installation are under `qrconnect pair`, and the pairing
  exchange itself is **not implemented in this release** — `pair` exits 1 and says that nothing was
  sent, instead of inventing a handshake without an endpoint contract.
- **Membership is the gate.** The connection exists for registered qril.io members: `pair adopt`
  requires an account id, the endpoint must be `qril.io` or a subdomain (a lookalike host does not
  pass), and `qril-prepare` refuses to stage a dataset without an active member pairing. A local
  development pairing (loopback, `--dev`) is marked as such and **cannot** produce a DataVault
  staging directory. The tool cannot verify a membership offline — it reports *unverified until the
  QRIL API answers* instead of pretending, and the real enforcement sits on the server.
- **The record is scoped and expiring.** `pair adopt --endpoint URL --token-file FILE` stores a token
  obtained out of band in `pairing.json` (mode 600, state directory, never a dataset), with a
  device id, an expiry (90 days by default) and scopes from a one-entry allowlist (`datasets:read`).
  An order scope cannot be stored because this release does not know one.
- **`pair status` prints a fingerprint, never the token**, plus the file mode and an overdue expiry
  reported as *not usable* rather than quietly as paired. Plain `http://` to a remote host is
  refused; loopback is allowed for local development.
- **Revocation is local first.** `pair revoke` deletes the record even with no network and says
  plainly that the server was not notified, so a token must also be revoked in the QRIL account.
- **`qrconnect qril-prepare --dataset DIR --out DIR`** stages one dataset for a DataVault import:
  dataset identity, every partition with its SHA-256, the manifest excerpt, and `README.txt` whose
  first line is "nothing has been sent". `--include-data` copies the partitions and verifies each
  copy; metadata only is the default.
- **A network guard is a test, not a promise.** One test replaces `socket.connect` and
  `socket.create_connection` and runs `version`, `doctor`, `pair status`, `qril-prepare` and
  `manifest`: zero connections. The release gate still wants a monitor on a real machine — the test
  proves the code path, not the binary.
- 22 tests. Suite 296 → 318.

### Added — light mode for the control centre (WP-14, second slice)

- **The control centre follows the operating system's colour scheme.** Light mode is a token swap on
  the same stylesheet, not a second page: same markup, same server rendering, no JavaScript, and the
  `color-scheme` meta tag tells the browser both schemes exist.
- **Contrast is computed, not eyeballed.** A test parses the two palettes out of the stylesheet and
  asserts the WCAG ratio (≥ 4.5:1) for foreground, muted text, accent and all three status colours
  in both schemes — 16 assertions, because "looks fine on my monitor" is not a check.
- Verified in a real browser with `prefers-color-scheme: light` emulated: white background, dark
  text, readable tiles (screenshot in `qril-share/QRIL-CONNECT-UI-LIGHT-2026-11-23.png`).
- Suite 279 → 296.

### Added — the rollover report: the seam of a continuous series (WP-13, second half)

- **`qrconnect rollover --dataset DIR [--max-gap-points N] [--report FILE]`** reads the rolls
  `continuous` recorded and checks them against the partitions. A declared roll whose day or
  contract the files do not show, two contracts covering one day, and a series with several
  contracts but no declared roll are **failures** — the manifest is derived data too.
- **The seam is printed, not adjusted away.** Every roll lists from/to, the volumes on both sides
  and the unadjusted price gap in points and per cent: this series is never back-adjusted, so the
  gap is the data, and naming it is what makes the claim checkable.
- **A calendar roll into less volume is `UNKNOWN`, not silence** (`ROLL_INTO_THIN_VOLUME`): the rule
  is "N sessions before expiry", so it is not a defect, but the days after the roll are thinner than
  the series suggests.
- `continuous` now records the volumes that decided each roll in the manifest, so the report does
  not have to re-read the source dataset to explain a seam.
- 8 tests. Suite 271 → 279. End-to-end on the demo dataset: 44 days, 2 contracts, one roll on
  2026-09-09, gap +9.00 points, exit 0.

### Added — the release bundle: installer, uninstaller, NinjaScript sources (WP-09, second half)

- **`qrconnect release-bundle --out DIR [--wheel W] [--commit SHA]`** builds
  `qril-connect-<version>-bundle.zip`: the wheel, `install.ps1`/`install.sh`,
  `uninstall.ps1`/`uninstall.sh`, the NinjaScript sources with `IMPORT.txt`, the licence files,
  `SHA256SUMS` and `manifest.json`.
- **No administrator, no PATH change, no registry.** The installer creates a virtual environment
  under the user's own directory, installs the bundled wheel and runs `qrconnect doctor`; the only
  network use is PyPI for dependencies, it is announced before it happens, and
  `-NoIndex`/`QRCONNECT_NO_INDEX=1` forbids it.
- **The uninstaller cannot eat a dataset.** It removes the environment, offers to remove the state
  directory (token, job queue) and prints that datasets were left alone. A test asserts the wording
  *and* that the only recursive delete targets the state directory.
- **The archive is reproducible and self-verifying:** fixed ZIP dates, sorted entries, a sha256 per
  member in `manifest.json`, `SHA256SUMS` covering every member, and a test that builds twice and
  compares the bytes. Scripts are shipped executable (0755) on POSIX.
- **The installer was hardened by running it.** On the first end-to-end run pip answered "already
  installed with the same version" (a PYTHONPATH in the environment) and installed no console
  script; both scripts now force-reinstall the bundled wheel without dependencies and refuse to
  report success if `qrconnect` is missing.
- 12 tests. Suite 259 → 271.
- End-to-end on Linux, from a real wheel: bundle built (164 KiB), `sha256sum -c SHA256SUMS` all OK,
  `install.sh` into a fresh prefix → `doctor` green, `reconcile` PASS (exit 0) and FAIL (exit 2)
  against a real execution dataset, `uninstall.sh` removed the venv, kept the state directory and
  left the dataset intact.
- Not proven here: the PowerShell scripts have never run on Windows (no `pwsh` on this host) and the
  net48 add-on build is Windows-only. The bundle is Linux-verified only.

### Added — reconciliation against the broker's statement (WP-12, second half)

- **`qrconnect reconcile --dataset DIR --statement CSV`** asks one question per statement row: does
  the dataset hold the same fill? Every disagreement records both values and the delta; the dataset
  is never modified, so the next reconciliation is a comparison and not a merge.
- **The verdict is the exit code** (0 `PASS`, 2 `FAIL`, 3 `UNKNOWN`). A fill the statement lists and
  the dataset lacks is a failure — the broker's own record is against us. A fill the dataset holds
  and the statement does not is `UNKNOWN`, because statements are exported for a window; with
  `--complete-statement` the same case becomes a failure.
- **An unknown is not rounded into agreement.** A commission or fill time that only one side reports,
  or that differs beyond the tolerance, leaves the verdict `UNKNOWN` (`RECONCILE_UNSETTLED`) and the
  row is named.
- **Statements are third-party exports.** Headers are matched through an alias table
  (`Account`/`Symbol`/`B/S`/`Fill Price`/`ExecID`/`Time`), a zone-less time requires `--tz`, and a
  statement without the columns that identify a fill is refused rather than matched by position.
- **The dataset's manifest is verified first**; a tampered dataset is refused before any comparison,
  because a confident answer about the wrong bytes is worse than no answer.
- 15 tests. Suite 228 → 259 on this branch.
- Fixed: manifest verification assumed every partition lives under `bars/`, so an execution dataset
  (`executions/`, `trades/` at the root) was reported as missing its own files. Paths now resolve
  against the dataset root first, then `bars/`.

### Added — local control centre with an explicit pairing step (WP-14, first slice)

- **A read-only control centre at `/ui`**, served by `qrconnect serve`: overview (datasets, quality
  verdicts, queue counts), dataset list and detail (manifest, coverage, failing cells), jobs, and a
  *Limits* page that names what this release does not do instead of rendering a zero.
- **Pairing instead of a token in a URL.** `serve` prints a single-use link with a 120-second code;
  opening it exchanges the code for an `HttpOnly; SameSite=Strict` session cookie (8 h). The code is
  consumed on first use, compared in constant time, and the exchange is the only unauthenticated
  route — the server stays loopback-only. A cookie opens the JSON API too; it is the same proof.
- **Server-rendered, no JavaScript.** The page ships its own stylesheet and loads nothing: no CDN,
  no font, no telemetry. A CSP header (`default-src 'none'`) says so, and a test asserts no
  `http(s)://`, no `<script`, no `src=` in any page.
- **Every dynamic value is escaped.** Dataset names come from the file system; a directory called
  `evil"><img src=x onerror=alert(1)>` is rendered as text (tested).
- The UI shows only what the API can prove. There is no live latency, no account balance and no
  order flow on these pages because this release has no source for them.
- 9 tests; verified in a real browser against the demo dataset (screenshots in
  `qril-share/QRIL-CONNECT-UI-*-2026-11-23.png`).

### Added — support bundle (WP-09, first half): a diagnostic file that cannot leak

- **`qrconnect support-bundle --out FILE [--root DIR] [--state DIR] [--token-file F]`** writes one ZIP
  with `doctor.txt`, dataset metadata (names, counts, statuses — **not one row of market data**), job
  metadata reduced to basenames, and `redactions.json` saying what was replaced and how often. It is
  the file a user is asked to attach to a public issue, which makes it the file that must not carry a
  token, a home directory or a Windows profile path.
- **The scan runs on the bytes, not on the intention.** Every member is searched for the token value
  after redaction; a hit raises `RedactionError` and nothing is written. The end-to-end test hides a
  token inside a *dataset name*, so the redaction is proven against real content and not against a
  value that occurs nowhere.
- **The bundle is reproducible**: no timestamp, fixed ZIP entry dates, a sha256 per member in
  `bundle.json` — two bundles of one installation are byte-identical, so "changed" means the state
  changed rather than the file being regenerated.
- 11 tests. Suite 217 → 228.

### Added — trading-hours templates and sessions that cross midnight (WP-13)

- **`qrconnect calendar FILE --start D --end D`** prints what a template claims for each day:
  sessions in the calendar's zone and in UTC, and the holiday override with its halt time.
  `--json` writes the whole window.
- **Two shipped templates** under `packages/data-contracts/calendars/`: CME equity index futures
  ETH (Sun 17:00 – Fri 16:00 CT) and RTH (08:30 – 15:15 CT), with the 2026 closures and half days.
  Martin Luther King Jr. Day and Presidents Day are deliberately absent: those are normal Globex
  sessions. The file states its source and that CME can change the hours.
- **A session is now identified by the day it opens.** Coverage in both validators (bars and ticks)
  is keyed by session, not by the bar's calendar day, so an ETH bar at 02:00 Tuesday is judged
  against Monday's 17:00 session instead of being called outside the session or a missing day.
  This is what made a trading-hours template unusable before.
- **Holidays say how much of the day survives.** `segments` overrides the day (an empty array = no
  session opens on a half day) and `halt_at` truncates the session that ends on that day — CME's
  12:00 CT halt cuts the previous evening's session short, which a day-level segment cannot express.
  An `early_close` with neither is **unmodelled**: the day is `UNKNOWN`, never a guessed close.
- The session schema documents the two new optional fields; both shipped templates are validated
  against it in the test suite. 10 new tests; the suite is 223 on this integration branch
  (206 before WP-00 and this package).

### Added — support bundle (WP-09, first half): a diagnostic file that cannot leak

- **`qrconnect support-bundle --out FILE [--root DIR] [--state DIR] [--token-file F]`** writes one ZIP
  with `doctor.txt`, dataset metadata (names, counts, statuses — **not one row of market data**), job
  metadata reduced to basenames, and `redactions.json` saying what was replaced and how often. It is
  the file a user is asked to attach to a public issue, which makes it the file that must not carry a
  token, a home directory or a Windows profile path.
- **The scan runs on the bytes, not on the intention.** Every member is searched for the token value
  after redaction; a hit raises `RedactionError` and nothing is written. The end-to-end test hides a
  token inside a *dataset name*, so the redaction is proven against real content and not against a
  value that occurs nowhere.
- **The bundle is reproducible**: no timestamp, fixed ZIP entry dates, a sha256 per member in
  `bundle.json` — two bundles of one installation are byte-identical, so "changed" means the state
  changed rather than the file being regenerated.
- 11 tests. Suite 217 → 228.

### Added — source depth before an export (WP-00)

- **`qrconnect depth --csv SRC [--tz ZONE] [--start D] [--end D] [--json FILE]`** answers "what do I
  actually have" in one streaming pass: rows, days with data, first and last day, calendar span and
  rows/day (min/median/max) per instrument and contract, plus duplicate timestamps and a tick
  breakdown by `last`/`bid`/`ask`.
- Days are counted in the **requested zone**, not in UTC: a 19:30 ET session is one day in New York
  and two in UTC, and the report says which one it used instead of silently picking one. A source
  with local timestamps and no `--tz` is refused.
- `--start`/`--end` filter the measurement and report `rows_outside_period`, so "3 days" can be read
  against the period that was asked for.
- Completeness stays `UNKNOWN` here with a pointer to `validate`: depth is a measurement, not a
  verdict. 7 tests, including the UTC-day trap, the duplicate count and the missing-zone refusal.

### Added — the queue and the manifests are readable over the API (WP-07, second half)

- **`GET /v1/jobs`, `GET /v1/jobs/{id}`, `GET /v1/datasets/{name}/manifest`.** The read-only API now
  exposes what the agent knows instead of only what it produced: the queue in submission order
  (state, kind, source, counts, quality status) and one job with its full state history. A queued job
  reports `rows: 0, partitions: 0` — progress is measured, never estimated.
- `qrconnect serve --state DIR` points the server at a job state directory; without it the endpoint
  answers with an empty queue rather than inventing one.
- A job id from a URL is refused before it reaches the file system (separators, leading dot), and a
  manifest request is resolved inside the dataset root — `..%2f` stays a 400/404, not a read.
- OpenAPI 3.1 document extended for all three paths; tests cover listing, history, the id refusal and
  the manifest read against a real exported dataset.

### Added — job engine (WP-05): a queue that outlives the process

- **`qrconnect jobs submit|list|show|run|resume|cancel|recover`.** A request is validated and written
  to a state directory (`~/.local/state/qril-connect/jobs`, `--state` or `$QRCONNECT_JOBS`) before any
  work happens, so several exports can be queued, the terminal closed, and the agent left to work.
  Validation up front is the point: missing source, a local-timestamp source without `--tz`,
  missing columns, a complete dataset that would be overwritten, a second writer on the same output
  directory, and insufficient free space are all refused before the queue accepts the job — each
  with the numbers in the message.
- **"Is this job still running?" is answered by the kernel.** The worker holds an OS file lock on
  its job for the job's lifetime; `kill -9` releases it, so `jobs recover` tells an orphaned job
  from a live one without heartbeat heuristics. A recovered job becomes `INTERRUPTED` and is
  **not** rerun silently — resuming someone else's dataset is their decision, not the queue's.
  Recovery also repairs the one thing a killed process cannot: a manifest left at `IN_PROGRESS` is
  set to `PARTIAL` with `interrupted_by` naming the recovery.
- **Cancel is checked before a partition is written**, not after: `export_rows`/`export_ticks` gained
  a `before_partition` hook for exactly this. The first version checked after the write and stopped
  one partition too late — a cancel that still writes a partition is not a cancel.
- **A job never says `COMPLETE` unless the manifest does.** If the two disagree the job is `PARTIAL`
  and records why; the manifest stays the artefact and the job record points at it.
- Disk space is checked as a **lower bound** (free ≥ source size) and warned below 2×, because how
  much Parquet compresses is a property of the data and not something this tool may promise.
- 22 new tests, including a real `SIGKILL` of a worker after the 27th of 30 partitions: the job is
  `INTERRUPTED`, the manifest is `PARTIAL` after recovery, and resume writes exactly the five
  partitions the checkpoint did not cover (checkpoint every 25 — the crash window is measured, not
  claimed). Suite 178 → 200.

### Added — readiness assessment and NT8 re-sync

- `docs/GAP-ASSESSMENT.md`: the master plan's §23 deliverable — inventory, reusability,
  module-by-module conformance (OB-01 … OB-11), licence and rights status, assessment of every
  historical export path, security status of the order path, contract gaps, prioritisation,
  work packages with dependencies and acceptance, effort bands and the publication gates.
- **NT8 fixes made after the extraction are back in the tree** (WP-02b,
  `docs/audit/WP-02b-NT8-RESYNC.md`): a connection-state change now publishes the account snapshot
  immediately (the panel stayed empty after pairing/reconnect), and the per-instrument counter block
  is capped at 200 rows sorted by activity — 1,605 instruments were 287,525 B, over
  `Protocol.MaxFrameBytes`, so every session setup threw and the device looped on reconnect every
  2.5 s. Self-test 127 → 132 checks; one of the new checks proves the pre-fix row shape still
  throws, so the cap is asserted against the cause and not against a symptom.
- Assessment finding **S10**: the local API has no token and no pairing; it relies on loopback
  binding alone. Recorded as a blocker for the API gate, not fixed here.

### Added — execution and trade sync (WP-12)

- **`qrconnect executions --csv SRC --out DIR`** imports fills, writes them natively to
  `executions/<account>/<day>.parquet`, and derives FIFO round-trips into `trades/` — one dataset,
  two file trees, every file marked `native` or `derived` in the manifest. The derived series never
  touches the native records, so a disputed number walks back to its fills.
- **De-duplication that reports itself.** An exact repeat of `(account, execution_id)` is collapsed
  *and counted*; the same id with different price or size is a conflict — first record kept, dataset
  `FAIL`, because one of the two is wrong and the tool cannot know which. Ids are unique per account,
  not globally: two accounts may legitimately reuse a broker-local id.
- **Missing fees are not zero.** `commission: null` keeps `net_pnl` null and the dataset `UNKNOWN`;
  commission is prorated per unit across partial fills.
- **16 tests** (`tests/test_executions.py`): partial fills become their own round-trip chunks, FIFO
  ordering, the sign of a short, an open position reported as open, byte-identical partitions over two
  runs, account separation, and a local timestamp without `--tz` refused.
- Five codes registered in `rules.py` (`DUPLICATE_EXECUTION`, `DUPLICATE_EXECUTION_CONFLICT`,
  `MISSING_COMMISSION`, `INVALID_EXECUTION`, `UNCLOSED_TRADE`), so `test_rules.py` now also scans
  `executions.py` for emitted codes.

### Added — rule registry and a report you can hand to someone else (WP-08)

- **`rules.py`: every finding code with its meaning**, and both emitters (`quality.py`, `tick.py`)
  now refuse a code that is not registered. That guard immediately found three tick-only codes
  nobody had documented (`DUPLICATE_TICK`, `DUPLICATE_SEQUENCE`, `QUOTE_WITH_VOLUME`) and one
  severity that differed between the two contexts — recorded, not "fixed" by guessing.
  Severity stays per site (a closed-day row is fatal for bars, advisory for ticks); the registry
  fixes the vocabulary, which is what users filter on.
- **The HTML report moved to `report.py` and escapes everything.** The previous version interpolated
  contract names, finding details and the dataset id straight into markup — and those values come
  from third-party data, so a `<script>` in a contract name was stored XSS in a file the user opens.
  The new page escapes every value, contains no script, no external stylesheet, no image and no
  `http(s)://` reference, and appends an appendix that explains each code that actually fired.
- **9 new tests** (`tests/test_report.py`) and **6 registry tests** (`tests/test_rules.py`): hostile
  strings stay text, the page references nothing outside itself, the output is byte-identical over two
  renders, every emitted code is registered and every registered rule is emitted. Suite 141 → 155.


### Added — API token (WP-07, part 1)

- **The local API requires a bearer token on every path**, including `/v1/health`. Loopback is not
  authentication: on a shared machine any local process can reach a loopback port. The token is
  generated on first start (32 random bytes, hex), written with mode 600 into the user state
  directory (`~/.local/state/qril-connect/api-token`, override with `--token-file` or
  `$QRCONNECT_TOKEN`) and **never into the dataset**, so a dataset can be copied or shared without
  carrying a credential. Comparison is constant-time; an unauthenticated request gets 401 before
  routing, so it learns nothing about which paths exist. OpenAPI declares the scheme.
- Tests: 86 → 93. New: every path 401 without a token, wrong token refused, token file mode 0600 and
  outside the dataset, existing token reused and not rewritten, environment override leaves the file
  untouched, write methods refused *before* authentication.
- Closes assessment finding S10 (`docs/GAP-ASSESSMENT.md`); an explicit pairing flow is a product
  task, not a security gap.

### Added — data contracts v2 (WP-03): the six missing records

- **`execution`, `order`, `position`, `account_snapshot`, `export_job`, `dataset_manifest`** — the
  records a trade/research pipeline needs and that were absent from the seven v1 schemas. Design
  rules held throughout: `null` is not `0` (`commission: null` = not reported, `0` = reported zero,
  with `commission_source` required), every state list is closed (`order.state` includes `unclear`
  so a lost confirmation is a recorded fact instead of a retry), and timestamps stay integer
  microseconds.
- **Native vs. derived is now a contract, not a convention** (`SCHEMA.md`): a fill is never replaced
  by a round-trip, a position is a reported snapshot and not the sum of the tool's own fills, and
  `export_manifest` (one export run) is a different record from `dataset_manifest` (the dataset as a
  citable object).
- **Research state is separate from validation** (`dataset_manifest`): `quality.status` starts at
  `UNKNOWN`, and `research.status` only moves by a human decision that names its purpose. `holdout`
  is `null` when nobody stated it.
- **48 negative tests** (`packages/sdk-python/tests/test_contracts.py`): one valid reference record
  per schema plus mutations that must be refused — missing `schema_version`, an invented property, an
  unknown enum value, `0` or a negative quantity where direction is `side`, a fee with no origin, a
  float in a microsecond field, a checkpoint without a checksum, a dataset that claims `PASS` with a
  status nobody defined. Suite 93 → 141.
- One defect the tests caught while being written, now documented inside the test: JSON Schema
  accepts `1.0` as an integer, so only a fractional value proves the timestamp defect — the first
  version of that assertion was a test that could not fail.

## [0.1.0] — 2026-12-11

First tagged release. Data core only — no NinjaTrader add-on, no GUI.

### Added — 0.1 completion (data core, still no add-on)

- **Partitioned export.** `qrconnect export` now writes `bars/<instrument>/<contract>/<YYYYMMDD>.parquet`
  (and `.csv` with `--format csv`), so coverage, resume and verification work per day and per
  contract instead of per file. Two runs of one input are byte-identical (`tests/test_export.py`).
- **Manifest before data, `PARTIAL` on abort.** The manifest is written before the first data
  file, and a run that stops early leaves it saying `PARTIAL` with what was written. No dataset
  can exist without a manifest: the writer refuses such a directory (`require_manifest`).
- **Checkpoint and `--resume`.** Completed partitions are recorded with their checksum and are
  skipped on resume only while that checksum still matches.
- **Tick data.** `qrconnect export --kind tick` writes `ticks/<instrument>/<contract>/<YYYYMMDD>.parquet`
  with `price_type` (`last`/`bid`/`ask`), `price`, `volume` and an optional `sequence`. Ticks are judged
  as ticks: a duplicate is an exact repeat of time+price+volume (several trades legitimately share one
  microsecond), a repeated `sequence` within the same session is a duplicate, quotes carry no volume,
  and coverage is per day and price type. `qrconnect validate` recognises a tick dataset by itself.
- **`qrconnect continuous`.** Derived continuous series with `volume` or `calendar` roll rules,
  forward-only, rolled at a day boundary, never back-adjusted, source untouched (tested), every
  roll recorded with the volumes or the expiry that decided it.
- **`qrconnect mcp`.** Read-only MCP server over stdio with four tools (`list_datasets`,
  `get_quality`, `get_manifest`, `read_bars`), no path arguments, no write tool, capped reads.
- **`qrconnect mock`.** The read-only API over a temporary synthetic dataset, for building API
  clients without NinjaTrader or market data.
- **`qrconnect doctor`.** Prints what the installation can and cannot do.
- **Agent surfaces.** `llms.txt` and three skills under `skills/` (export, validate, move a
  dataset), each stating the commands, the exit codes and the traps.
- **`BENCHMARK.md` + `benchmarks/benchmark.py`.** A reproducible benchmark: 500,000 bars export
  in 30.0 s and validate in 31.5 s on the machine named in the file, including what the numbers
  do not cover.
- **`KNOWN_LIMITATIONS.md` and `TRADEMARKS.md`.** The honest list (no `.ncd` reader, no add-on,
  reference parity only against a second export, memory proportional to input) and the naming
  boundary (NinjaTrader Group, LLC; exchange marks; QRIL names).
- **CI gates.** `mypy --strict`, coverage ≥ 85 % (currently 88 %), a determinism job comparing
  partition checksums across two runs, an SBOM, a wheel/sdist build with a clean-venv install
  test, and a packaging job that fails if the package cannot be built at all.

### Fixed

- **The package could not be built.** `pyproject.toml` declared `authors = [{ name = …, url = … }]`,
  which PEP 621 forbids; `python -m build` failed on `get_requires_for_build_sdist`. The wheel and
  sdist now build, install into a fresh venv and uninstall without leftovers (verified).
- **Dataset identifiers were not deterministic.** `new_dataset_id` used `hash()`, which changes
  per process, so two exports of one source differed in bytes. They are now derived from a SHA-256
  of instrument, contracts, period and source checksum — the premise of a manifest checksum.
- **`qrconnect export` silently treated local timestamps as UTC** when `--tz` was omitted
  (`args.tz or "UTC"`). It now refuses a local-time source without an explicit zone, which is the
  defect this tool exists to prevent.
- **Checkpoint rewriting was O(n²).** A year of one-minute data rewrote the whole checkpoint per
  partition; it is now flushed every 25 partitions and once more on exit. Export throughput on the
  benchmark workload went from 6.4k to 16.7k rows/s.
- **`quality.py` re-read every partition after an export wrote it.** The exporter now passes the
  rows it already holds.
- **The exporter held the source twice.** The CSV was read into a list of dicts and then converted
  into bars, so both representations were alive at once. The reader is now a stream and the bars are
  released before the report is built: peak RSS for 500,000 bars fell from 965 MB to 636 MB (−34 %)
  with byte-identical partitions, and export throughput stayed at ~15.8k rows/s. `benchmark.py` now
  measures that path instead of its own in-memory fixture.
- **The lint gate was red without anyone touching the code.** `ruff>=0.6` was unpinned and the rule
  set was whatever the installed release enabled by default; ruff 0.15 widened that default from 59
  to 413 rules, so `ruff check packages/sdk-python` began reporting 37 findings in `src/` and
  `tests/` — on a green tree. The version is now pinned (`ruff==0.17.6`) and the selection is
  written down in `pyproject.toml`, so a lint verdict changes when that file changes, not when a
  dependency resolves differently. The 48 findings the written-down rule set still produced were
  fixed: 33 by safe autofix, 13 by reviewed unsafe autofix, 2 by hand (two nested `if` blocks in
  `export.py` and `quality.py`).


### Added — Python data core (0.1.0.dev0)

The research half of the product, runnable today without NinjaTrader:

- `packages/sdk-python`: `qril-connect` package and `qrconnect` CLI — deterministic Parquet writer,
  export manifest with SHA-256 per file, coverage matrix with `PASS`/`FAIL`/`UNKNOWN` verdicts and
  evidence, reference comparison against an independent NinjaTrader export, read-only loopback API
  with an OpenAPI description, synthetic demo dataset with three deliberate defects.
- `packages/data-contracts`: seven versioned JSON schemas plus `SCHEMA.md`, including the rules a
  schema cannot express (OHLC bounds, duplicate identity, session alignment, DST shifts).
- Exit codes as an interface: `0` PASS, `1` usage, `2` FAIL, `3` UNKNOWN.
- Tests run on Linux, macOS and Windows in CI; the demo's three defects are asserted exactly.
- Architecture decision recorded: the local agent is this Python package, bundled as one executable,
  rather than a second implementation in .NET (`ARCHITECTURE.md`, `apps/local-agent/README.md`).

### Fixed

- CI no longer fails on `main` for a missing project: the .NET job checks whether the extracted core
  is on the ref and reports a warning instead of a false red build.
- `README.md` no longer says the licence is pending while `LICENSE` (Apache-2.0) is in the tree.

### Added — WP-01, repository governance
- Licence set to Apache-2.0 (`LICENSE`), with `NOTICE` drawing the boundary to
  NinjaTrader binaries and market data.
- `PROVENANCE.md`: origin and rights chain per file, including the checked
  external influences and the result of the code comparison.
- `THIRD_PARTY_NOTICES.md`: build-time and host-provided dependencies.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `SUPPORT.md`,
  `ROADMAP.md`, `ARCHITECTURE.md`, `COMPATIBILITY.md`.
- Pull request template with scope, secret and data-contract checks.
- Issue templates, CI skeleton (build + self-test + secret scan, no publishing),
  `gitleaks` configuration, `.gitattributes`, `.editorconfig`.

### Added — WP-02, extraction
- Core library, NinjaTrader add-on and the self-test project extracted into this
  repository, with the provenance and security audit recorded in
  `docs/audit/WP-02-EXTRACTION-AUDIT.md`.

### Not included (deliberately, see ROADMAP)
- No historical data export yet. No local agent. No API. No installer.
- No order submission in any public build.

## [0.0.0] — 2026-11-06
- Repository bootstrap: README, SECURITY, GitHub connection notes, branch
  protection script. No code.