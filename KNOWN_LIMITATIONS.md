# Known limitations

This file is a release gate, not an apology. An item stays here until a test or a measured
run removes it. If something is not listed here and not tested, assume it is unsupported.

Last reviewed: 2026-12-16, for `0.2.0.dev0` (`main`; `v0.1.0` on 11.12.2026 is the data core only).
What changed at this review: the 0.2 line is merged into `main` (`13c8830`) — 711 pytest checks
and 301 C# self-test checks green on `main` @ `7dc1146`; the product page is live and the tag
`v0.1.0` exists; PyPI is still not published. The 2026-11-26 entry still holds: the four areas that had no
endpoint (connections, one quote, diagnostics, QRIL pairing) have one, `GET /v1/executions` lists the
trade-sync datasets, export progress states an exact partition total plus a measured throughput, the
Windows window has run (screenshots on the product page), and the net48 add-on builds with 0 errors
on the reference host. What did **not** change is the sentence below about NinjaTrader: on that host
the internal connector occupies `QrilConnector.Core.dll` / `QrilConnector.Nt8.dll`, and this add-on
builds under the **same assembly names** — installing it would replace the feed that serves
production rather than add to it. A live pull therefore needs a NinjaTrader that is not also the
production feed, and that is a decision, not a build.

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
- **The Windows half of the bundle is unproven.** `install.ps1`/`uninstall.ps1` are written and
  checksummed, but no Windows host ran them here. The `net48` add-on does build on the reference
  host (0 errors, NT8 8.1.8.4) — that is a compile proof, not an install proof: nothing has copied
  it into `Documents\NinjaTrader 8\bin\Custom` and started NinjaTrader with it. Treat the
  PowerShell path and the installed add-on as untested until the acceptance run is recorded.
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

- **No NinjaTrader history has been read end-to-end.** The host inventory is recorded in
  `COMPATIBILITY.md`; not one `.ncd` file was decoded, because nothing in this release reads that
  format.

- **Both halves of the pipe exist; a live pull from NinjaTrader has not happened.** `qrconnect
  history` implements the agent half of protocol 1 (`hist.request` / `hist.block` / `hist.done` /
  `hist.error`) and is tested against a stand-in add-on, including the refusal paths: a sequence
  gap, a closed pipe before `hist.done`, a float price, an oversized block, a stream hash that does
  not match. The add-on half is `packages/core/HistoryPipe.cs` (framing, block split, hash, named
  pipe) with `apps/nt8-addon/Nt8HistorySource.cs` over `BarsRequest`. What has been proven is the
  contract and the compile: 31 self-test checks over a duplex stream, a golden stream hash that the
  Python side computed, frames written by C# read back and verified by the agent's own
  `HistoryStream`, and a `net48` build against NT8 8.1.8.4 with 0 errors on the reference host.
  What has **not** been proven is the one thing only NinjaTrader can answer: that `BarsRequest`
  returns the rows this code expects, for a real contract-day, twice, byte-identically. That needs
  the add-on installed inside NinjaTrader on a licensed host, and until then "reads history from
  NinjaTrader without a manual CSV step" is an unfinished sentence, not a feature.
  **Measured 2026-11-26:** the build half is confirmed again on the reference host (`dotnet build`
  without `NinjaTraderDllDir`: 0 errors, `QrilConnector.Core.dll` 123 392 B, `QrilConnector.Nt8.dll`
  71 168 B), and the install half is blocked for a reason worth writing down: that host's
  `bin\Custom` carries the **internal** connector under exactly these two assembly names, and it is
  the one feeding production. Copying this build in would replace it. "Not installed" here means
  "would take the live feed with it", not "did not get to it".

- **Reference parity is not closable in 0.1, by construction.** `qrconnect verify` compares a
  dataset with a *second, independent* export of the same period. In 0.1 the only ingest path is
  NT8's own CSV export, so a dataset built from that CSV and compared with that CSV agrees with
  itself: the comparison proves the pipeline is consistent, not that it matches NinjaTrader's
  storage. Two independent ingest paths are needed — the 0.2 add-on (reads NT8 directly) or an
  NCD reader (not planned while the format is unspecified). Measured 2026-11-06: the reference
  host holds 8,339 `.ncd` minute files (60 MB) and 2,142 tick files (492 MB) and no CSV export at
  all, so even the self-comparison has no input yet.
- **NinjaTrader 8.1.8.4 is the only version read during development.** See `COMPATIBILITY.md`
  for what is verified and what is expected-but-unverified. No NinjaTrader version is
  "supported" by this release, because no add-on ships here.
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
