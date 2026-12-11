# NinjaTrader 8 add-on — state, evidence, open items

This file records what the add-on in `apps/nt8-addon` can do, what was measured on
the trading machine, and what is still open. It is written the way the rest of
this repository is: a claim without a command, a log line or a number behind it
does not belong here.

Last measured: 2026-12-11, against the live system (`prod-vps`, read-only) and the
trading machine (`vmd210001`, NinjaTrader 8.1.9.3).

## What the add-on is

A NinjaScript add-on (`QrilConnector.Nt8`, net48) that reads what NinjaTrader
already holds and sends it over one WebSocket to the QRIL connector gateway. It
never writes to NinjaTrader, never logs in to a broker and never submits an order
on its own: the order path exists in the core behind a gate that is closed by
default (see "Trading gate" below).

Two channels, one socket:

| Channel | Content |
|---|---|
| `md` | ticks (`last`/`bid`/`ask`), bars (1m…), quotes, contract details |
| `acct` / `exec` | account items, positions and position snapshots, orders, fills, order state |

Plus a local named pipe (`\\.\pipe\qril-connect`) for history on demand and price
snapshots — the path that lets a user pull history out of NT8 without the manual
CSV step. It is independent of the QRIL configuration: without
`C:\qril\connector.json` the socket stays passive, but the pipe still serves
history.

## Build and installation

| Step | Command | State |
|---|---|---|
| Core (netstandard2.0), any OS | `dotnet build packages/core/QrilConnector.Core.csproj -f netstandard2.0` | builds |
| Self-test (net8.0), any OS | `dotnet run --project tests/selftest/QrilConnector.SelfTest.csproj` | 301 checks, green |
| Add-on (net48) | `dotnet build apps/nt8-addon/QrilConnector.Nt8.csproj` | **Windows only**, needs a licensed NT8 |
| Install | copy the two assemblies to `Documents\NinjaTrader 8\bin\Custom`, restart NT8 | documented in `COMPATIBILITY.md` |

The add-on cannot be built on a hosted runner: it references NinjaTrader's own
assemblies, which are proprietary and not redistributable. CI therefore builds the
core and the self-test and says so; the net48 build is a manual, recorded step.

## What was verified on the device (2026-12-10, build 0.7.0)

- net48 build: 0 errors; self-test on the device: 125 of 125 green.
- `hello` after restart: `connector_version 0.7.0`, `nt_version 8.1.9.3`,
  `channels md/acct/exec`, `features ["bracket","bars"]`.
- `acct.orders_snapshot` arrived for the first time — 4 audit rows, account
  `LFE15077506140002` with `complete=true` (10 orders), the paper accounts empty.
- No bar loss after the buffer policy change: `DroppedBars`/`DroppedBarVolume`
  stayed 0; the large `DroppedKurs` figure is the pre-policy legacy count.

## What changed in 0.7.1 (this tree)

- **Order snapshot** (`acct.orders_snapshot`, package 4): full order book per
  account at bind time and every 300 s, with `complete`/`error` so a missing order
  is never silently read as "cancelled". `exec.order_state` only reports changes.
- **Loss accounting**: `DroppedBars` / `DroppedBarVolume` on the client, a
  per-kind counter in the spool, and a throttled line in the device log.
- **Buffer policy (rule 4a)**: a full spool evicts only frames explicitly marked
  as expendable (ticks, quotes). Bars, fills and account frames are written
  beyond capacity instead of being dropped — they cannot be re-requested. A new
  expendable frame is refused when a one-shot frame is in front.
- **Log rotation**: `C:\qril\connector.log` rolls at 8 MiB, one predecessor is
  kept (`connector.log.1`). Before this, the file reached 785 MB and was deleted
  at session end, which is exactly when the history is needed.

## Open items (not fixed here, and why)

### Reconnect cadence — measured, cause narrowed, not fixed

24 h window ending 2026-12-11 19:00 UTC, from `connector_audit`:

| Metric | Value |
|---|---|
| `disconnected` rows | 241 |
| `connected` rows | 236 |
| `hello` rows | 193 |
| measurable connect→disconnect pairs | 187 |
| pairs shorter than 5 s | **86** |
| median session | 5.6 s |
| p10 / p90 | 0.7 s / 47.3 s |
| longest session | 4277 s |

The device log names the client-side symptom:

```
Fehler: Aufgabe 'empfangen' abgebrochen: System.Net.WebSockets.WebSocketException
  (0x80004005): The remote party closed the WebSocket connection without
  completing the close handshake. ---> System.ObjectDisposedException
```

i.e. a 1006 — the TCP connection is torn down without a close frame. The gateway
logs the connection as `[accepted]` and does **not** log a close reason, so the
close happens below the application (proxy, keepalive or the OS), or the
application closes without logging. Two candidates remain, and neither is proven:

1. a proxy/idle timeout in the `nginx → uvicorn` path;
2. the server side dropping the socket while a `send` is in flight.

No data is lost in the meantime: `gaps` stays 0 or single-digit and `dropped` is 0
in every session's counters. **Next step is not more client code** — it is a close
log on the gateway (record `close_code`, `close_reason`, session duration) plus one
controlled run with the proxy read timeout raised. Until that exists, any "fix"
here would be a guess.

### Trading gate — closed by the system, not by a person

```
scope=global key=* armed=0
reason="Reconciliation: Globex:MNQ 12-26 gemeldet -1 / Fills 0"
set_by=system
```

The gate is not an operator decision on this installation: the reconciliation
found a reported position of −1 with no matching fills and locked the path. Lifting
it is a trading action and stays with the operator; nothing in this repository
does it automatically.

### 99 orders `UNKNOWN`

The ledger holds 99 orders whose final state was never observed (584 `FILLED`, 523
`CANCELED`, 3 `REJECTED`, 1 `WORKING`, 1 `PENDING_CONFIRMATION`). They are DAY
orders from earlier sessions; NT8 no longer lists them. The order snapshot added in
package 4 can only confirm what is *currently* at the venue — for the rest, a
broker statement is the only evidence. The ledger keeps them `UNKNOWN` on purpose:
a guessed final state is worse than an open finding.

### NinjaTrader login after a hard stop

If NT8 is killed rather than closed, it demands the login on the next start. That
is an operator step; the add-on cannot and should not store credentials.

## Autostart

The logon task `QRIL NT8 Host` existed but was **disabled** (last run 2026-10-30,
result `0xFFFFFFFF`), so NT8 did not come back after a logout. It is enabled as of
2026-12-11: trigger at logon of the account, `Interactive` logon type, action
`C:\Program Files\NinjaTrader 8\bin\NinjaTrader.exe` with no arguments — no
quoting, because there is nothing to quote.

Verified with `Get-ScheduledTask`: state `Ready`, trigger `MSFT_TaskLogonTrigger`.
Not verified: an actual logout/login cycle. That needs the operator.
