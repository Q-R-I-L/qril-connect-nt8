# WP-02b — Re-sync of the NT8 fixes that were made after the extraction

**Date:** 2026-11-23 · **Branch:** `wp/wp-02b-nt8-resync` (on `origin/main`)
**Status:** code ported, core built and self-tested on Linux; **net48 build of the add-on not
re-verified** (see §4). No merge, no release.

---

## 1. Why this work package exists

The add-on and the core were extracted on 06.11.2026 (WP-02). The internal engine line kept
moving afterwards. Measured on 2026-11-23 by file diff against the internal source:

| File | Internal mtime | Substantive change since extraction |
|---|---|---|
| `apps/nt8-addon/AddOn.cs` | 2026-11-19 21:56 | yes — account state change as a publish trigger |
| `packages/core/Integritaet.cs` | 2026-11-19 21:56 | yes — cap on per-instrument rows |
| `apps/nt8-addon/Nt8HostAdapter.cs` | 2026-11-11 20:00 | no — only the inverse of the redactions from WP-02 |
| `packages/core/BarAggregator.cs`, `Protocol.cs`, `ConnectorClient.cs`, `FrameSpool.cs` | 2026-11-11 20:00 | no — only redaction inverses |

So: two real fixes, plus comment noise that must **not** be carried back (the internal copies still
say `Blueprint §x.y`, `connector_gateway/protocol.py`, and `C:\qril\…`). The port therefore applied
the two behavioural hunks by hand instead of copying files. Everything else in the internal files
is older than or equal to the extraction, not newer.

## 2. What was ported

### 2.1 `AddOn.cs` — account state change publishes immediately

`QrilRuntime` now keeps `_kontoStatus` (last seen connection state per account). A change — for
example `Connected` after a reconnect — counts as a **new authoritative snapshot** and is published
at once, instead of waiting for NinjaTrader to fire the next `AccountItem` and for the 1 s throttle
to expire.

Consequence that matters: after pairing or a reconnect the account panel was empty until NT8
happened to push a value. The panel now fills from the state change itself.

### 2.2 `Integritaet.cs` — cap on per-instrument rows

The counters block travels in `hello` and `heartbeat` and is therefore subject to
`Protocol.MaxFrameBytes` (262,144 B). Measured on the internal line: **1,605 instruments =
287,525 B**, so `Frame.ToJson()` threw on every session setup and the device fell into a 2.5 s
reconnect loop (≈1,450 sessions/h).

Fix as ported: at most 200 instrument rows, sorted by activity (deterministic), totals unchanged,
`instrumente_gesamt` and `instrumente_weitere` added so the diagnostic block stays honest about
what it left out.

## 3. Evidence

```
dotnet build packages/core/QrilConnector.Core.csproj -c Release -f netstandard2.0
                                                     → 0 Errors (37 pre-existing doc warnings)
dotnet run --project tests/selftest/QrilConnector.SelfTest.csproj -c Release
                                                     → 132 checks, 0 failures, "ALLE PRÜFUNGEN GRÜN"
```

Self-test count went from 127 to 132. The five new checks are the regression test for §2.2, and one
of them proves the *cause*, not just the symptom:

| Check | What it asserts |
|---|---|
| `Instrumentenzeilen gedeckelt` | 2,000 instruments produce exactly 200 rows |
| `Summe bleibt trotz Deckel vollstaendig` | `summe.erfasst` still counts 2,000 |
| `Rest wird als Zahl genannt` | `instrumente_gesamt=2000`, `instrumente_weitere=1800` |
| `hello mit 2 000 Instrumenten bleibt unter MaxFrameBytes` | the real frame serialises without throwing |
| `ungedeckelter Block sprengt MaxFrameBytes` | the pre-fix row shape **throws** `InvalidOperationException` — the cap hits the cause |

The last check was written twice: the first version used a one-field row shape and *passed as a
false negative* (2,000 tiny rows stayed under the limit), which is why the row shape is now the one
the counter actually wrote before the fix. Recorded here because a test that cannot fail is worse
than no test.

## 4. What is **not** verified

- **The add-on does not compile on Linux.** `net48` needs the NinjaTrader assemblies; the change in
  `AddOn.cs` is therefore not compile-checked by this run. It must be built on the licensed Windows
  host before the branch is trusted — same rule as WP-02 §2.
- **No runtime observation** of the account panel or of a long-lived session after this change.
  The evidence for §2.1 is the internal measurement that motivated the fix, not a reproduction here.
- `Cancel`/`Modify` and the order guard remain as they were in WP-04; this package touched neither.

## 5. Gate this package sets

- [ ] `net48` build of `apps/nt8-addon` on the Windows host, 0 errors, both DLLs produced (WP-09)
- [ ] one reconnect observed on the reference installation with the account panel filling from the
      state change (WP-09 acceptance)
- [x] core builds `netstandard2.0` on Linux, 0 errors
- [x] self-test 132/132 green, regression test for the frame cap present
- [x] no internal references reintroduced (`Blueprint`, `connector_gateway`, customer names)
