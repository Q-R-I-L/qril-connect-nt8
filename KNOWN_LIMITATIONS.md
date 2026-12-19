# Known limitations

This file is a release gate, not an apology. An item stays here until a test or a measured
run removes it. If something is not listed here and not tested, assume it is unsupported.

Last reviewed: 2026-12-19, for `0.2.1` (`v0.2.0` on 17.12.2026, `v0.1.0` on 11.12.2026 is the
data core only). What changed at this review: `0.2.1` is a patch on the 0.2 line — `tzdata` is
declared for Windows (a clean Windows profile failed in `demo` before that; `docs/TEST-MATRIX.md`
§17.4b), `doctor` loads a real IANA zone, the add-on's optional switch file lives under
`%LOCALAPPDATA%\QRIL Connect\connect.json`, and comments/docstrings are English. 723 pytest
checks and 309 C# self-test checks green; `net48` add-on build 0 errors on `vmd210001`.
The 0.2 line (merged `13c8830`, released `v0.2.0`): 720 pytest checks and 304 C# self-test
checks; the product page is live and PyPI is still not published. The 2026-11-26 entry still
holds: the four areas that had no endpoint (connections, one quote, diagnostics, QRIL pairing)
have one, `GET /v1/executions` lists the trade-sync datasets, export progress states an exact
partition total plus a measured throughput, the Windows window has run (screenshots on the
product page), and the net48 add-on builds with 0 errors on the reference host.

NinjaTrader on the reference host (updated 2026-12-16): the operator approved installing the
add-on built from this tree into NT8 on `vmd210001` (backup kept); the live history pull and the
reference comparison were then measured (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md`). The
internal connector occupies the same assembly names, so this was an operator decision, not a
silent swap. A separate NinjaTrader installation (fresh VM, gate 2) and the SIM order matrix
still need a host that is not the production feed — or an explicit SIM approval.

## Not in this release

- **No `.ncd` reader.** NinjaTrader's `db\minute` and `db\tick` files use a format that is not
  officially specified. A reader built against a reverse-engineered layout breaks without
  warning on the next NinjaTrader build, and it would decode data whose distribution rights
  are unclear. The roadmap keeps it as *not planned* until the licensing question is answered
  in writing. `qrconnect` therefore takes CSV (and any canonical source) as input, not `.ncd`.
- **No NinjaTrader add-on ships in 0.1.** Release 0.2. Everything in 0.1 runs without NinjaTrader
  installed. The add-on source is in the tree (`apps/nt8-addon/`) and builds for `net48` against
  8.1.8.4, but nothing here is a released artefact and no installer places it inside NT8.
- **No order entry, no broker login, no account handling.** Not before 0.3, SIM-only, behind a
  separate security review. There is exactly one order *endpoint* and it is guarded: `POST
  /v1/orders` judges the order against the policy file, answers with a code and its reasons, and
  sends nothing unless the policy is armed. `qrconnect guard show|write` is the only writer of that
  file, and both the agent and `OrderGuard`/`OrderGateway` (`packages/core`) read it fail-closed: no
  file means orders disabled, `dry_run` stays on unless switched off in writing, a policy that
  cannot be parsed disables everything rather than most things. The add-on answers `order.submit`
  on the same pipe and advertises the capability as `orders` in its greeting — an add-on that does
  not offer it gets no order frame at all, so "not supported" never looks like "sent and lost".
  **Open, and deliberately so:** the live run against NinjaTrader (the `net48` build and a SIM
  order matrix of §17.3 exist only as a build proof), cancel/modify under the guard from this
  direction, and reconciliation after an unclear order status.
- **The flatten plan is not wired to a trigger.** `OrderGateway.PlanFlatten` turns positions and
  working orders into cancels plus closing market orders, and every closing order goes through the
  same guard — but nothing in this tree calls it from NT8 (no menu item, no pipe command), and the
  cancels are counted, not sent. A manual flatten in NinjaTrader itself is untouched.
- **The packaged executable has not run on Windows.** `qrconnect agent` and the PyInstaller recipe
  (`apps/local-agent/`) are built and exercised on Linux; the Windows `.exe`, its code signing and
  the shortcut that a real installation needs are produced by the Windows CI job and have not been
  run on a licensed host. A Linux build proves the recipe, not the target — `webbrowser.open`, the
  console window and the Defender/SmartScreen behaviour differ, and none of the three is measured
  here.
- **No live tick stream.** Permanently out of scope (master plan §24.4): the NT8 delivery path
  adds tens of seconds of latency, and calling that live would be a false claim. What exists is a
  snapshot on demand (`qrconnect quotes`): one price, when it happened, when it was read, and a
  verdict. It does not update itself, and `FRESH` means "usable when it was taken", not "current
  now". Bid/ask appear only if an add-on reports them; the one here holds no depth subscription, so
  the field is absent and the screen says it is absent.
- **The quote path has not been run against NinjaTrader.** `quote.snapshot` inherits the status of
  the history pipe: the framing is proven on both sides (23 tests, 11 self-test checks, frames
  written by C# read back by the agent's own `quotes.snapshot()`), the `net48` add-on builds with 0
  errors, and what a live `BarsRequest` returns is unmeasured until the add-on runs inside NT8.
- **No connection screen.** `qrconnect addon` reports what the pipe answers — product, versions,
  protocol, capabilities — and nothing about what is *installed*: no scan for NT8 installations, no
  account overview, no heartbeat history. Those need the Windows host and a GUI, and an add-on that
  is not running cannot be asked anything at all.
- **One write path, and it is the export queue.** `POST /v1/jobs` creates an export, and
  `POST /v1/jobs/{id}/cancel|resume` stops and re-queues one; the server runs the queue itself, so a
  job created in the window actually starts. Everything else is read-only: no setting can be changed
  over the API, and **the browser control centre has no order form at all** — the order ticket belongs to the window
  that holds the token, and it is gated by the policy file (see the two write paths above). The browser control centre at `/ui`
  carries all twelve areas of §10.2 in their read-only form (overview, connections, datasets,
  integrity, quotes, trades & executions, contracts & rollover, orders & risk, API, QRIL, jobs,
  diagnostics, settings, limits) and has no form that writes — the write path belongs to the client
  that holds the token. Missing besides that: a chart/graph view, which needs a plotting dependency
  this release does not carry, and every page that would show something without a source (an order
  book, a heartbeat history, a latency chart) says so instead of drawing an empty frame.
- **The Windows installer has run; a fresh VM has not.** Measured 2026-12-16 on the trading host
  (`vmd210001`): `release-bundle` 17 members, SHA256 sums verified; `install.ps1 -Prefix
  C:\qril\qcn-install-test` created a venv, installed pyarrow 26.0.1 + qril-connect 0.2.0.dev0,
  `qrconnect doctor` ok, exit 0; `uninstall.ps1 -KeepState` removed the venv, exit 0. And the
  net48 add-on built from `main` @ `c301cfe` is installed in NT8 8.1.9.3 on that host and serves
  the pipe (0.7.1, 0 errors, self-test 301 green). Measured 2026-12-19 in a **brand-new local
  Windows profile** (new user, no prior state, `vmd210001`): the first run exposed a missing
  runtime dependency — Windows has no IANA time-zone database, so `qrconnect demo` failed with
  `ModuleNotFoundError: No module named 'tzdata'` after a green `doctor`; fixed on
  `fix/windows-tzdata-dependency` (`tzdata; sys_platform == "win32"` in the wheel, doctor loads a
  real zone). Rerun: install → doctor → demo → validate → uninstall all as documented, exit 0/0/0/2/0,
  dataset untouched (`docs/TEST-MATRIX.md` §17.4b). Still unproved: the same steps on a **fresh
  Windows VM** (gate 2), and a signed `.exe` / SmartScreen.
- **QRIL pairing is a member feature and has no transport.** An account is required, the endpoint
  must be qril.io, and staging without an active member pairing is refused. What the tool cannot do
  is verify the membership — that only the QRIL API can, and there is no API in this release. The local record exists (scoped, expiring, revocable offline)
  and the staging directory exists, but no request is ever made: there is no endpoint contract and
  no DataVault import API in this release. `qrconnect pair` refuses rather than guessing a handshake.
- **Reconciliation reads statements as CSV, not as PDF.** A broker that only offers a PDF statement
  needs the CSV export or a converted copy; the tool does not guess at a layout it cannot parse.
- **Positions and accounts are imports, not a sync.** `qrconnect positions` / `accounts` write what a
  CSV snapshot says at one moment. There is no live pull from NT8, no subscription, and
  `completeness` stays `unverified`: the file cannot prove that every open position is in it — only
  the broker can. A `PASS` here means the rows are internally consistent, not that the set is complete.
- **No cloud, no registration, no telemetry.** The tool makes no network call.
- **The job queue has no scheduler and no write API.** `qrconnect jobs run` is the only worker: there
  is no cron-like schedule, no `POST /v1/jobs`, no cancel over HTTP, and one worker per state
  directory. The queue is readable (`GET /v1/jobs`), but nothing starts it for you.
- **A support bundle is metadata only, on purpose.** It carries names, counts, statuses and the
  doctor output — no market data, no environment dump. If a maintainer needs a row to reproduce a
  defect, that row has to come through a channel the user chooses knowingly.
- **A job does not rewrite what a killed run left behind.** If the process dies, the files written
  after the last checkpoint (25 partitions) are on disk but not in the checkpoint; resume rewrites
  those partitions and the checksums land in the manifest. Nothing is deleted silently, and nothing
  is guessed.

## Verified against little, stated plainly

- **The `.ncd` format is not decoded.** The host inventory is recorded in `COMPATIBILITY.md`; not
  one `.ncd` file was decoded, because nothing in this release reads that format. History from a
  running NT8 **is** read through the add-on's pipe since the live pull of 2026-12-16
  (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md`).

- **The live pull works, and its add-on findings were fixed and re-measured.** Measured
  2026-12-16 on the trading host (NT8 8.1.9.3, add-on from this tree next to the live channel):
  MNQ 12-26, trade day 2026-12-11, 1,380 minute rows over protocol 1 for exactly the session
  2026-12-10 23:00 UTC .. 2026-12-11 22:00 UTC (CSV span 23:01 .. 22:00), hash matched,
  `truncated false`, exit 0; 2026-12-15 likewise 1,380 rows (2,529 cached rows trimmed instead of
  over-delivered); data partitions and source CSV byte-identical over two runs each; quote
  snapshot `FRESH` (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §6). Tick pulls carry the same
  session window and were verified live on a 4-minute window (238 ticks, all inside, 309,318 cached
  ticks outside dropped). Remaining named limits: the session window comes from the bundled CME
  equity-index ETH template only for the mapped roots ES/MES/NQ/MNQ/YM/MYM/RTY/M2K (other
  instruments must pass `--calendar`), and `--tz` only sets partition days (calendar days in that
  zone, so evening bars belong to the previous day); the manifest and quality report carry
  timestamps and request ids, so they are not byte-identical across runs even where the data
  partitions are.

- **Reference parity now has its two paths — measured 2026-12-16.** `qrconnect verify` compares a
  dataset with a *second, independent* export of the same period. For 0.2 the two paths exist: the
  add-on pulls from a running NT8 over the pipe, and NinjaTrader's Historical Data Manager exports
  the same day via Tools → Export → Historical Data. That export is headerless
  (`YYYYMMDD HHMMSS;open;high;low;close;volume`) — `load_reference_csv` reads it positionally since
  `fix/verify-nt8-reference`. Measured on `vmd210001`: MNQ 12-26 1m, trade day 2026-12-11,
  **1,380 reference rows, 1,380 dataset rows, matched 1,380 (100.0 %), best offset 0 min, status
  PASS, `summary {}`** (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §7). Earlier state (2026-11-06):
  the reference host held 8,339 `.ncd` minute and 2,142 tick files and no CSV; that is why the
  gate was open then, not a missing feature of `verify`.
- **NinjaTrader 8.1.8.4 is the only version read during development.** See `COMPATIBILITY.md`
  for what is verified and what is expected-but-unverified. The live pull of 2026-12-16 ran on
  NT8 8.1.9.3; no NinjaTrader version is "supported" by this release, because no add-on ships
  with it.
- **Performance is measured on synthetic data on one Linux machine.** See `BENCHMARK.md` for
  the number, the command and the exact machine; nothing there covers years × many symbols on a
  Windows trading host.
- **Memory follows the export, not the verdict.** Judging a dataset streams it: 150,000 and 500,000
  bars both peak near 90 MB, because a contract keeps one summary per session, not its rows. The
  *exporter* still holds the whole bar list before it sorts and partitions it (310 MB at 500,000
  bars), which is the block a decade of ticks would run into. Duplicate detection is per partition:
  a duplicated row in the same file is found, a duplicated *file* shows up as doubled coverage
  rather than as a de-duplicated dataset.
- **Continuous series roll at a day boundary**, not intraday. A session that straddles a roll
  is taken wholly from one contract. Rolling intraday would need a per-second volume history,
  which a 1-minute export does not contain.
- **Contract delivery months are parsed from the contract code** (`MNQ 12-26`, `MNQZ26`).
  Unconventional naming yields no delivery date, and the volume roll rule then keeps the
  contracts in the order they appear rather than guessing.

## The event log and the resource page

- **The log rotates by size only** (`agent.log`, `agent.1.log`, …, default five files of 1 MB).
  There is no time-based retention, no syslog target and no log shipping: a file on disk, bounded,
  so it cannot take the trading host down. `log_keep` and `log_level` are configuration keys.
- **It stores events and counts, never data.** `export.finished` says how many rows were written,
  not which ones; no price, no dataset row, no account number is logged. The pairing URL and its
  code are printed once to the console and never written to the log, because that code is a
  single-use credential.
- **Redaction is a transformation, and it is tested as one:** the file is read back in the tests,
  not the viewer. A token that reaches the log is a bug, not a rendering setting.
- **The Windows half of the process measurement is implemented but not exercised here.** POSIX
  reads `procfs` and `getrusage` and is covered by tests; the Windows branch uses
  `psapi.GetProcessMemoryInfo` and `GetProcessTimes` and reports `null` with a reason wherever it
  cannot answer, but no Windows host has run it in this release.
- **A disk walk is bounded, and it says so.** It stops at 20 000 files or 2 s (1.5 s on a page
  view) and reports `at least` with the limits it used, rather than blocking the page on a full
  scan. Two files that vanish mid-walk are counted as unreadable, not as zero-byte files.

## Known sharp edges

- **`--tz UTC` on a local-time source is the bug this tool exists to prevent.** Passing it
  converts wall-clock times as if they were UTC. The tool cannot detect the mistake, because
  the input genuinely says "no zone".
- **Coverage needs `--start`/`--end` to see missing edge days.** Without a requested period, a
  missing first or last day falls outside the observed window and cannot be judged.
- **A calendar is a claim.** `qrconnect` judges against the calendar you give it. A wrong
  holiday list produces confident, wrong `FAIL` or `PASS` verdicts.
- **`quality_report.json` is a snapshot.** It is not invalidated automatically when the parquet
  files change; `qrconnect validate` recomputes, and `qrconnect manifest` re-checks the hashes.
- **Windows without a desktop session** builds and self-tests the C# core, but the add-on path
  is manual and unverified by CI. No hosted runner has NinjaTrader.
