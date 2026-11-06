# Local agent

The process that does the work: takes a job, pulls history from the add-on, converts, validates,
writes Parquet and a manifest, serves a read-only API.

**It is not a second implementation.** The agent *is* the Python package in
`packages/sdk-python` (`pip install qril-connect`, CLI `qrconnect`), started with `qrconnect serve`
or — from 0.2 — `qrconnect agent`. For a packaged Windows build it is bundled into one executable
with PyInstaller, so end users install neither Python nor .NET.

## Why Python and not .NET

`ARCHITECTURE.md` originally planned a .NET 8 agent. That was dropped before any agent code existed,
for one reason: the conversion and validation logic is the product. If the agent and the SDK each
carry their own implementation, the two will disagree about a dataset — and the product's whole claim
is that a verdict can be reproduced. One implementation, one verdict.

The rest follows from that: the core runs on Linux, macOS and Windows, so it is tested in CI on all
three instead of only on a licensed Windows machine; Parquet, DuckDB and the research toolchain are
native to the language the audience already uses; and the NinjaTrader add-on stays C# because it has
to run inside NinjaTrader.

Cost, stated plainly: a bundled executable is roughly 40 MB, it needs code signing before we ship it,
and the build matrix gains a packaging step. That is cheaper than two authorities on data quality.

## Responsibilities

| Owned by the agent | Owned by the add-on |
|---|---|
| job state, checkpoints, resume | instrument and contract list |
| conversion to Parquet/CSV | `BarsRequest` history from the provider |
| validation, coverage, manifest | account, position, fills |
| read-only local API (loopback + token) | order submission (gated, SIM only) |
| optional QRIL integration | nothing that blocks the UI thread |

The boundary rule from `ARCHITECTURE.md` still holds: the add-on enqueues and hands out blocks, it
never converts, validates or writes files on NinjaTrader's threads.

## Status

0.1 ships the agent's data core and the CLI. The add-on side of the pipe, the job engine and the
packaged Windows build land in 0.2. Until then `qrconnect export` reads a canonical CSV and
`qrconnect validate` / `verify` work on any dataset on disk.
