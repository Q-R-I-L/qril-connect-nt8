# NinjaTrader 8 add-on — state, evidence, open items

This file records what the add-on in `apps/nt8-addon` can do, what was measured on
the trading machine, and what is still open. It is written the way the rest of
this repository is: a claim without a command, a log line or a number behind it
does not belong here.

Last measured: 2026-12-17, against the live system (`prod-vps`, read-only) and the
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
| Self-test (net8.0), any OS | `dotnet run --project tests/selftest/QrilConnector.SelfTest.csproj` | 304 checks, green (measured 2026-12-17) |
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

## What is live on the trading host (measured 2026-12-17)

- The add-on installed in `Documents\NinjaTrader 8\bin\Custom` was built on 2026-12-16 22:42
  from `main` @ `312d00f` (DIR `C:\qril\connect-build-312d00f`); both DLLs replaced the previous
  build. `connector_devices` reports `connector_version 0.7.1`, `nt_version 8.1.9.3`,
  `last_status CONNECTED` with fresh heartbeats.
- `acct.orders_snapshot` arrives every 300 s: 7,309 audit rows at 2026-12-17 15:02 UTC, the latest
  `complete=true` for all five accounts.
- `connector_trading_gate` is `armed=0` with `set_by=system` ("Reconciliation: ..."), set at
  2026-12-17 11:18 UTC. The underlying position/fill difference was resolved by 12:22 UTC
  (position flat, fills net 0); arming the gate is an operator decision with `confirm='ARM'`.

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

### Reconnect cadence — cause measured: the client's 45 s watchdog, not the proxy

Updated 2026-12-17. The watchdog fix (`beb9bd6`: a successful `SendAsync` counts as liveness and
both timestamps are read with `Volatile`) is on `main` and in the build on the trading host
(`main` @ `312d00f`). Live measurement after 0.7.1:

- 24 h window ending 2026-12-17 15:30 UTC: 15 `connected`, 15 `disconnected` —
  `client_getrennt code=1012` 4, `code=1005` 4, `sender_tot: WebSocketDisconnect` 4,
  `superseded` 2, `kanal_weg: AttributeError` 1. The 213-of-255 `superseded` pattern from
  2026-12-11 is not observed.
- Since the first 0.7.1 hello (2026-12-16 17:23 UTC): 4 `connected`, 3 `disconnected`
  (2 `superseded`, 1 `kanal_weg: AttributeError`).

The original measurement that named the cause follows.

Updated 2026-12-16. The earlier version of this section said the gateway does not log a close
reason and named a proxy idle timeout as a candidate. Both are corrected by measurement:

- The gateway has recorded the reason of every session end since 2026-11-19 (`connector_audit`,
  `event='disconnected'`, `detail.grund`; `ConnectorConnection.merke_grund` in
  `connector_gateway/hub.py`, `_sitzung_abschluss` in `routes.py`).
- nginx sets `proxy_read_timeout 3600s` and `proxy_send_timeout 3600s` on `/connector/` — an idle
  timeout there is not the cause.

24 h window ending 2026-12-11 19:00 UTC, device `dev_b71829d0c9234dffa6c1`, from `connector_audit`
(250 `connected`, 255 `disconnected`, 200 `hello`; `heartbeat_lost` 0):

| `grund` on `disconnected` | Count |
|---|---:|
| `superseded` | **213** |
| `sender_tot: RuntimeError` (TCPTransport closed) | 21 |
| `client_getrennt code=1005` (no status frame) | 8 |
| `sender_tot: WebSocketDisconnect` | 5 |
| `kanal_weg: AttributeError: 'NoneType' object has no attribute 'get'` | 5 |
| `client_getrennt code=1012` (service restart) | 2 |
| `kanal_weg: OperationalError: database is locked` | 1 |

`superseded` is the hub closing an **older** connection for the same device when a new one
registers (`ConnectorHub.register`, close 1000 "superseded"). 213 of 255 are therefore not
network drops: the device opens a new connection while the old one is still registered. The
earlier "86 pairs shorter than 5 s" is the same thing seen from the session durations — the old
session is cut when the new one arrives.

The device log (`C:\qril\connector.log`, 2026-12-10 19:30:52–19:32:12) names the trigger:

```
19:30:52.674  Core: Sitzung offen
19:32:12.202  Core: Sender endet beim Buendel (200 Frames, 10502 offen): OperationCanceledException
19:32:12.207  Fehler: Aufgabe 'wache' abgebrochen: System.TimeoutException: keine Server-Nachricht seit 45 s - Sitzung gilt als tot
```

So the 45 s silence watchdog (`ConnectorClient.cs`, task `wache`) fires while the send backlog
holds 10,502 frames; the sender is cancelled mid-batch, the client reconnects, and the server
books the old session as `superseded`. The server counted 8 heartbeats for that session
(`herzschlaege: 8` in the disconnect audit row) and has an independent 5 s heartbeat loop
(`ConnectorConnection._takt_schleife`); why the client had seen no server message for 45 s is not
proven — either its receive path starves while the send path is blocked, or the watchdog reads
the session's `_letzteEmpfangen` across threads without a memory barrier (`ConnectorClient.cs`,
non-volatile field). What is proven is that a draining session must not be torn down by that
watchdog.

Current state (measured 2026-12-16): the last 24 h show 9 `connected` / 9 `disconnected` — 6 ×
`client_getrennt code=1012` (app container restarts) and 3 × `sender_tot: WebSocketDisconnect`;
**no `superseded`**. NT8 on the trading host has been running since 2026-12-10 18:31 (pid 3316),
the spool sits at 0–29 open frames and `connector.log` ends with `gesendet 18819328 (224/10s)`.

Open: the five `kanal_weg: AttributeError: 'NoneType' object has no attribute 'get'` session
deaths on 2026-12-10 are **traced**: `_db_im_thread` swallows a store failure and returns `None`
(its docstring says so), and `_konto_frame` called `ergebnis.get("ok")` on that `None` for
`acct.positions_snapshot` — the exception escaped `_handle_frame` into the receive loop. Fixed on
the QRIL branch `fix/connector-snapshot-store-guard` (`214023224`): guard the `None` and a
regression test (`tests/test_connector_snapshot_store_guard.py`) that fails with the exact
AttributeError before and passes after. The client watchdog fix is on
`fix/client-watchdog-progress` (`beb9bd6`); neither branch is deployed to the trading host — both
need a maintenance window (NT8 restart, image rollout).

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
