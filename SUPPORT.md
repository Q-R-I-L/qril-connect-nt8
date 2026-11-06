# Support

## Status

This project is **pre-release**. There is no support, no SLA and no promised
answer time. Nothing here is ready to be used with a live trading account.

## Where to ask

| Kind | Where |
|---|---|
| Bug, wrong data, crash | issue tracker **once it is public** (not enabled yet) |
| Security problem | do **not** open an issue — see `SECURITY.md` |
| Question about your own setup | the maintainer, via the contact on the organisation profile |
| Commercial or research collaboration | the maintainer |

Nothing sensitive goes into an issue: no account numbers, no tokens, no
statements of your broker, no raw market data. If a diagnosis needs data, reduce
it to a synthetic example.

## What a useful report contains

1. Add-on version and `NinjaTrader.Core` file version (Help → About).
2. Windows version, .NET Framework version.
3. What you did, what you expected, what happened.
4. The relevant log lines — the add-on logs to the NinjaTrader log, the agent to
   its own log file. Both redact secrets by design; check anyway.
5. Whether it reproduces after a restart, and whether it reproduces on a
   different instrument.

## What we will not do

- Run your trading strategy for you, or tell you whether it is profitable.
- Support modified builds, forks that removed the security defaults, or
  installations where the API was exposed beyond loopback.
- Recover data exports we did not create.
