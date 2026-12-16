# Windows acceptance run — the add-on inside NinjaTrader 8

Status: **partly executed.** The history pull, the pipe greeting and the quote snapshot were run
on the trading host on 2026-12-16 — evidence and the two add-on findings are in
`docs/audit/WP-04-LIVE-PULL-2026-12-16.md`. The clean-VM install/uninstall part (gate 2) and the
SIM order matrix were not executed. Everything below remains the runbook for those open parts.

## Why the trading host cannot be used as it is

Measured on `vmd210001` (2026-12-16, read-only):

| Fact | Value |
|---|---|
| NT8 installation | one: `C:\Program Files\NinjaTrader 8`, version 8.1.9.3 |
| running NT8 | pid 3316, SessionId 2, started 2026-12-10 18:31 |
| local users | `Administrator` (active), `cloudbase-admin`/`cloudbase-init` (disabled) |
| `C:\Users\Administrator\Documents\NinjaTrader 8\bin\Custom\QrilConnector.*.dll` | `QrilConnector.Core.dll` 89,600 B (10.12. 12:54), `QrilConnector.Nt8.dll` 66,048 B (10.12. 12:56) |
| `C:\qril\connector.json` | 580 B (06.12. 21:24) — the destination of the live feed |
| `C:\` free | ~55 GiB of 99 GiB |

The internal connector on this user occupies `QrilConnector.Core.dll` / `QrilConnector.Nt8.dll`.
The product's `apps/nt8-addon` compiles under the **same assembly names** (project name
`QrilConnector.Nt8`). Copying it into this `bin\Custom` would replace the feed that serves
production, not add a pipe. The two ways to get a clean NinjaTrader are an operator decision:

### Option A — a second local Windows user on the same host (cheapest)

A different Windows account gets its own `C:\Users\<konto>\Documents\NinjaTrader 8\bin\Custom`
(the program directory is shared). The production user's `bin\Custom` and `connector.json` stay
untouched. Costs/risks to decide before starting:

- a new local account needs its own NinjaTrader login (the add-on cannot supply one) and a
  data connection or Playback data to have anything to export;
- two NT8 instances can run on this host (measured 30.10.2026), but two logged-in data feeds
  share one broker session — the operator must accept that;
- do **not** copy `C:\qril\connector.json` into the new profile: the product add-on must stay
  passive (no WebSocket to PROD). Only the named pipe `\\.\pipe\qril-connect` is opened.

### Option B — a separate Windows VM

Isolates the run completely (fit for a clean install/uninstall check, release gate 2). Needs a
licensed NT8 and a data source in the guest; no shared state with the trading host.

## What the product bundle does and does not install

`qrconnect release-bundle` ships `install.ps1` / `uninstall.ps1` (the Python agent, per-user
prefix) and the NinjaScript **sources** under `ninjascript/` — it does **not** install an add-on
into NT8. The sources are copied to `Documents\NinjaTrader 8\bin\Custom\AddOns\` (create it if
missing) and compiled inside NT8 via NinjaScript Editor → Compile. Alternatively build the
`net48` project on the host:

```
dotnet build apps\nt8-addon\QrilConnector.Nt8.csproj -c Release
```

(0 errors against NT8 8.1.8.4 / 8.1.9.3 is measured; the build must be run from a tree whose
commit is recorded — a generic `C:\qril\connector*` directory is not the repo).

## Run steps (after the operator has chosen A or B)

1. Record the exact commit of the tree the add-on was built from (`git rev-parse HEAD`) and the
   SHA-256 of both DLLs.
2. Start NT8 in the isolated profile. Confirm `Custom` holds the product DLLs and **no**
   `C:\qril\connector.json` exists (the pipe works without it; `C:\qril\connect.json` switches
   it: `history_pipe` defaults on).
3. Start the Python side in a clean venv from the wheel of the same commit:
   `qrconnect doctor`, then `qrconnect history --pipe qril-connect …` over one contract-day
   (minute bars), twice into two dataset directories.
4. Evidence to capture:
   - `qrconnect history` output: protocol 1, sequence/count/stream-hash accepted;
   - both exports complete (`status PASS` or `UNKNOWN` with the calendar reason), and the two
     manifests / partition checksums compared — the requirement is **byte-identical over two
     runs** for one contract-day;
   - `qrconnect addon` against the same pipe (greeting: product, versions, `features`);
   - the report of the run, dated, in `docs/audit/` (new file, not a claim in a table).
5. Clean up: stop NT8 in the test profile, uninstall the agent, remove the test profile (or the
   VM). Record install/uninstall evidence for gate 2 in the same report.

## Abort criteria

- Any sign the live profile's `bin\Custom` or `connector.json` changed → stop; this run must not
  touch the production feed.
- A missing `hist.done` or a hash mismatch is a finding, not a pass; write it to
  `KNOWN_LIMITATIONS.md` / `docs/audit/` rather than retrying silently.
- No order function is part of this run: the order path needs its own SIM matrix and explicit
  release approval (`KNOWN_LIMITATIONS.md`).
