# Architecture

Three components, one contract. The split exists so that no part needs the
others to be useful, and so that nothing expensive runs on a thread NinjaTrader
needs.

```
┌──────────────────────────────┐        named pipe (JSON lines)   ┌─────────────────────────────┐
│ NT8 add-on (net48)           │ ◄──────────────────────────────► │ Local agent (Python, bundled)│
│ apps/nt8-addon               │   requests, blocks, progress     │ apps/local-agent            │
│                              │                                  │                             │
│ - instrument / contract list │                                  │ - job engine + checkpoint   │
│ - BarsRequest history        │                                  │ - CSV / Parquet writers      │
│ - account, position, fills   │                                  │ - validation + manifest      │
│ - order submission (gated)   │                                  │ - local REST API (loopback)  │
└──────────────────────────────┘                                  └──────────────┬──────────────┘
                                                                                 │ Bearer token,
                                                                                 │ 127.0.0.1 only
                                                                  ┌──────────────┴──────────────┐
                                                                  │ CLI · Python SDK · notebooks │
                                                                  │ QRIL research platform       │
                                                                  │   (optional, opt-in)         │
                                                                  └──────────────────────────────┘
```

## Repository layout, and where the master plan's names landed

```
apps/nt8-addon/            NinjaTrader 8 add-on (net48): pipe host, BarsRequest, order gate
apps/local-agent/          the bundled executable entry point (packaging target)
apps/control-center/       launcher: launcher.sh / launcher.cmd -> `qrconnect agent`
packages/core/             C# core: protocol, spool, aggregator, history pipe, order guard
packages/data-contracts/   JSON Schemas, calendars, the order-policy fixture
packages/sdk-python/       the Python implementation: CLI, API, exporters, validators
packages/sdk-typescript/   generated types + a dependency-free API client
examples/                  runnable examples, executed by the test suite
benchmarks/                the reproducible benchmark
docs/                      gap assessment, audits, quickstart, release process
scripts/                   CI gates and frame cross-checks
website/                   claim-driven site generator
tests/selftest/            the .NET self-test (runs on Linux)
```

Master plan §12 lists `packages/exporters`, `packages/validators` and `integrations/qril` next to
`packages/sdk-python`, and says in the same paragraph that the structure is conceptual and to be
adapted after the code audit. It has been adapted, in one direction:

- **Exporters and validators are subpackages of the one Python distribution**
  (`qril_connect/exporters`, `qril_connect/validators`), not separate top-level packages. Reason:
  they ship as **one wheel**. Two distributions would need two version numbers, two changelogs and
  a compatibility matrix between them, and the second one would never be installed on its own —
  the validator exists to judge what the exporter wrote. The boundary is kept where it matters:
  the exporter writes, the validator reads and grades, and no validator can repair anything.
- **`integrations/qril` is `qril_connect/integrations/qril.py`** for the same reason: it is an
  optional part of the product, not a separate product. It is still the only module that knows a
  QRIL endpoint exists, and it is off by default.
- **`apps/control-center` carries the launcher and no pages.** The pages are
  `qril_connect/control_center` (server-rendered, Python) because they must use the same functions
  the JSON API answers with; a second implementation in another language would eventually disagree
  with the API. The app directory holds the two wrappers an installer points a shortcut at
  (`launcher.sh`, `launcher.cmd`) and the requirement they forward to: `qrconnect agent`, which
  resolves the roots, opens the single-use pairing URL and stops what it started
  (`qril_connect/agent.py`). The wrappers parse no arguments on purpose — `tests/test_launcher.py`
  fails if either grows a command of its own.
- `packages/core`, `packages/data-contracts`, `packages/sdk-python`, `packages/sdk-typescript`,
  `examples/`, `benchmarks/`, `docs/`, `tests/`, `scripts/`, `website/`, `.github/` match §12.

An empty directory named `packages/exporters` would have satisfied the list and nothing else. The
rule from §12.2 that actually matters is the one about the public code: a boundary you can name, a
test per claim, no module that quietly belongs to two layers.

## Why the boundaries sit where they sit

**The add-on does not export.** NinjaTrader raises market data and order events on
its UI thread. Anything slow there freezes the user's control centre and backs up
the market data queue — measured on the reference installation as a tick delay
growing from 88 to 186 seconds while the chart was live. The add-on therefore
only enqueues, and hands out blocks when the agent asks.

**The agent does not touch NinjaTrader.** It has no reference to a NinjaTrader
assembly. It is a normal .NET process: job state, conversion, validation,
manifest, HTTP. That is also what makes it testable on Linux.

**No port for the add-on.** The two processes talk over a named pipe. §9.1 of the
product requirements says "no public port by default" — a pipe makes that a
property of the design instead of a configuration someone can get wrong.

**The agent is Python, not .NET.** This was decided before any agent code existed.
The conversion and validation logic is the product: if the agent and the SDK each
had their own implementation, they would eventually disagree about a dataset, and
"a verdict you can reproduce" would stop being true. One implementation, one
verdict. The consequences are accepted deliberately: a bundled executable of about
40 MB, a code-signing step, and one more packaging target. In exchange the core
runs and is tested on Linux, macOS and Windows, and the research toolchain
(Parquet, DuckDB, pandas) is native to the language the audience already uses.
The add-on stays C# because it must run inside NinjaTrader.

**The API binds to loopback and needs a token.** Binding is enforced in code and
checked by a test, not promised in a document. Read access is the default;
write operations need an explicit permission.

## Data path for a history export

```
agent: job created (instrument, contract, type, range)
  → pipe: hist.request
  → add-on: BarsRequest per day block (NT8 asks the provider)
  → add-on: tick/minute rows, streamed in blocks
  → agent: append to CSV/Parquet, update checkpoint
  → agent: coverage + gap classification against the session calendar
  → agent: manifest (rows, bytes, sha256, source version, timezone, verdict)
```

Checkpoint before acknowledge: a block is only marked done after it is on disk.
A restart resumes from the last written block, never from the last requested one.

### Protocol 1: framing decided, and why

The open decision in the readiness assessment was "reuse `Frame` or use JSON lines". Decided
2026-11-23, implemented in `packages/sdk-python/src/qril_connect/history.py`:

- **One JSON object per line, UTF-8.** The order path already uses `Frame` with sequence numbers
  and decimal strings; a second binary framing would be a second thing to get wrong, and a line
  protocol is readable with `tail -f` on the pipe. Prices still travel as **decimal strings** — the
  JSON framing does not relax that rule.
- **The add-on greets first.** `hello` carries the protocol version, the add-on version and the
  NT8 version; a mismatch stops the pull rather than being negotiated silently.
- **`seq` is contiguous from 0.** A gap is refused, not skipped.
- **`hist.done` is the only successful ending.** EOF before it is a failure — a closed pipe is not a
  finished transfer.
- **`hist.done` may carry `rows_sha256`.** The agent computes the same hash over the canonical rows
  and refuses on a mismatch, so a block that changed on the way is caught instead of exported.
- **A frame is capped at 4 MiB and a block at the requested row count.** An unbounded block is a
  memory bug on the agent side, not a bigger dataset.
- **`truncated` is recorded, not smoothed.** NT8 returns what the platform holds; when that is less
  than was asked for, the pull ends in `UNKNOWN`.

The add-on side implements exactly this and nothing else: `packages/core/HistoryPipe.cs` carries
the framing, the contiguous `seq`, the block split (by rows *and* by bytes — a block that only
respects the row count is a memory bug on the agent side), the stream hash and the named pipe
`\\.\pipe\qril-connect`; `apps/nt8-addon/Nt8HistorySource.cs` is the only part that needs
NinjaTrader (`BarsRequest`). Three checks guard it, and they are deliberately independent:

1. `packages/sdk-python/tests/test_history.py` — the agent against a stand-in add-on, including
   every refusal path.
2. `tests/selftest/HistoryPipeChecks.cs` — the real server over a duplex stream, with a golden
   stream hash that the **Python** side computed; equal hashes mean both sides mean the same bytes.
3. `scripts/check_history_frames.py` — frames written by C# are read by the agent's own
   `HistoryStream`, which verifies sequence, counts and hash.

A live `BarsRequest` pull is not among them, because it needs a licensed host with the add-on
installed; `KNOWN_LIMITATIONS.md` states that boundary in the same words.

**The same pipe carries a price snapshot (OB-06).** `quote.request` / `quote.snapshot` /
`quote.done` reuse the framing, the 4 MiB cap and the greeting — one connection, one answer. The
shape is deliberately different from `hist.*`: a snapshot is a moment, so there is one snapshot
frame and one ending, and a second snapshot for one request is refused. The age of the price is
carried, not judged: `last_utc_us` (when the price happened) and `taken_utc_us` (when the add-on read
it) both come off the wire, and the verdict (`FRESH`/`STALE`/`UNKNOWN`) is the agent's, computed from
those two numbers — judging against the reader's clock would make the same snapshot fresh on one
machine and stale on another. Bid and ask are optional: an add-on without a depth subscription omits
them, and nothing turns the omission into a zero.

## Job state: the queue is the agent's memory

A request becomes a record in the state directory (`~/.local/state/qril-connect/jobs`, or
`--state`/`$QRCONNECT_JOBS`) before any bytes are written. `jobs run` is a separate act, which is
what makes a batch of exports possible at all: the user decides, the agent works.

- **Liveness is a lock, not a heartbeat.** The worker holds an exclusive OS lock on the job for its
  lifetime. A `kill -9` releases it, so "orphaned" is a fact the kernel provides rather than a
  timeout someone tuned. Recovery marks such a job `INTERRUPTED` and repairs a manifest left at
  `IN_PROGRESS`; it never reruns the job on its own.
- **Cancellation happens between partitions.** `export_rows` and `export_ticks` call a
  `before_partition` hook, so a cancel takes effect before the next file exists. A partition is
  written whole or not at all, and the manifest ends at `PARTIAL`.
- **The job record never claims more than the manifest.** If they disagree the job is `PARTIAL`;
  the dataset stays the artefact, the queue stays a pointer.
- One worker per state directory, enforced by a second lock. Two workers would write the same
  partitions, and "the same input gives the same bytes" would stop being true.

The queue deliberately has no scheduler and no HTTP endpoint yet: both turn "one process writes
this directory" into a distributed problem, and the add-on history path (WP-04) has to land first.

## What the contract enforces

- Prices and quantities are decimal strings on the wire. A JSON float is rejected,
  not rounded.
- `event_time` is the exchange time or it is `null`. Receive time is never written
  as exchange time.
- Data quality on the wire has four values: `ok`, `stale`, `partial`, `gap`. There
  is no `synthetic`. A reconstructed series may not travel as tick history. These
  describe one delivered block; the report's verdicts are `PASS` / `FAIL` /
  `UNKNOWN` per day. The mapping between both layers is in
  `packages/data-contracts/SCHEMA.md` — no wire flag turns into `PASS` on its own.
- Unknown depth is `UNKNOWN`, never `PASS`.
- Identical timestamps are not proof of duplicates; de-duplication uses
  `(source, seq)` or `execution_id`.

## Non-goals, by design

- No live tick stream to external chart terminals (the platform's delivery path
  adds 88+ seconds of latency; claiming "live" would be false).
- No order submission enabled by default. SIM first, live only after a separate
  review with an account allowlist, limits and a kill switch.
- No cloud requirement, no telemetry, no forced account.
