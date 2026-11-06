# Known limitations

This file is a release gate, not an apology. An item stays here until a test or a measured
run removes it. If something is not listed here and not tested, assume it is unsupported.

Last reviewed: 2026-11-06, for `0.1.0.dev0`.

## Not in this release

- **No `.ncd` reader.** NinjaTrader's `db\minute` and `db\tick` files use a format that is not
  officially specified. A reader built against a reverse-engineered layout breaks without
  warning on the next NinjaTrader build, and it would decode data whose distribution rights
  are unclear. The roadmap keeps it as *not planned* until the licensing question is answered
  in writing. `qrconnect` therefore takes CSV (and any canonical source) as input, not `.ncd`.
- **No NinjaTrader add-on, no DLL, no NinjaScript source.** Release 0.2. Everything in 0.1
  runs without NinjaTrader installed.
- **No order entry, no broker login, no account handling.** Not before 0.3, SIM-only, behind a
  separate security review. There is no order code path in this package at all.
- **No live tick stream.** Permanently out of scope (master plan §24.4): the NT8 delivery path
  adds tens of seconds of latency, and calling that live would be a false claim. Snapshot
  quotes only, in a later release.
- **No GUI.** CLI, read-only API and MCP. The control centre is 0.2/0.3.
- **No cloud, no registration, no telemetry.** The tool makes no network call.

## Verified against little, stated plainly

- **Reference parity covers one reference export per dataset, not the provider.** `qrconnect
  verify` proves agreement with a second export of the same period. It does not prove that the
  local NinjaTrader database is complete relative to the exchange or the data provider.
- **NinjaTrader 8.1.8.4 is the only version read during development.** See `COMPATIBILITY.md`
  for what is verified and what is expected-but-unverified. No NinjaTrader version is
  "supported" by this release, because no add-on ships here.
- **Performance is measured on synthetic data on one Linux machine.** See `BENCHMARK.md` for
  the number, the command and the exact machine; nothing there covers years × many symbols on a
  Windows trading host.
- **Continuous series roll at a day boundary**, not intraday. A session that straddles a roll
  is taken wholly from one contract. Rolling intraday would need a per-second volume history,
  which a 1-minute export does not contain.
- **Contract delivery months are parsed from the contract code** (`MNQ 12-26`, `MNQZ26`).
  Unconventional naming yields no delivery date, and the volume roll rule then keeps the
  contracts in the order they appear rather than guessing.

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
