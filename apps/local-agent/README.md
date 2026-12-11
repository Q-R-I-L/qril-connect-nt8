# Local agent

The process that does the work: takes a job, pulls history from the add-on, converts, validates,
writes Parquet and a manifest, serves a local API whose one write path is the export queue.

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

Cost, stated plainly: the bundled executable is **95 MB on Linux** (pyarrow dominates; measured on
the 0.2 branch, not estimated from a 40 MB guess), it needs code signing before we ship it, and the
build matrix gains a packaging step. That is cheaper than two authorities on data quality.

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

## Packaging: one executable, no Python on the machine

`main.py` and `qril-connect-agent.spec` build that agent into a single binary:

```bash
cd apps/local-agent
pyinstaller --clean --noconfirm qril-connect-agent.spec   # -> dist/qril-connect-agent(.exe)
```

Started with no arguments — what double-clicking an `.exe` does — the binary runs
`qrconnect agent`: bind the configured loopback port, print one pairing URL, open it in the default
browser, stop the server when the window closes. An agent flag as first argument (`--root`,
`--port`, …) is treated the same way; anything else (`version`, `doctor`, `export`, …) is passed
through, so one binary answers the whole CLI. `qril_connect/agent.py` holds the behaviour — this
directory holds an entry point and a recipe.

The spec collects the package data (`templates/calendars/*.json`, `openapi.json`), because a plain
freeze would ship a binary whose `qrconnect calendar` is empty. `console=True` on purpose: the
pairing URL expires in 120 s, and a URL the user cannot see has expired unseen. `upx=False`: a
compressed executable that antivirus products flag is not an easier install.

**Status.** The recipe is built and run on Linux (the checks are in the report of that release
branch); the Windows `.exe`, its code signing and the shortcut are built by the Windows CI job and
have not run on a licensed Windows host yet — a Linux build proves the recipe, not the target.

## Status

0.1 ships the agent's data core, the CLI and the control centre. `qrconnect agent` plus
the spec make the installer-free path; the add-on side of the pipe needs a Windows host. Until that
run exists, `qrconnect export` reads a canonical CSV and `qrconnect validate` / `verify` work on any
dataset on disk.
