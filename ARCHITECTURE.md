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
