# QRIL Connect for NinjaTrader 8

Open-source bridge between NinjaTrader 8 and external research tooling.

**Status: pre-release. Not announced, not supported, not ready for use.**
Do not redistribute this repository or build artefacts taken from it.

## Scope (planned)

- Historical futures data export (tick / minute / day) as CSV and Parquet
- Dataset manifests with SHA-256, provenance and coverage per instrument
- Data integrity report: gaps, duplicates, invalid records, `UNKNOWN` verdicts
- Local, loopback-only API + Python SDK for external research workflows
- Optional, explicitly enabled integration with QRIL research tooling

## Explicit non-goals

- No live tick stream to external chart terminals
- No order submission enabled by default (SIM only, after a separate release gate)
- No cloud dependency: the tool runs entirely on the user's machine

## Layout

```
apps/nt8-addon/            NinjaTrader 8 add-on (net48, Windows only)
apps/local-agent/          Local agent: jobs, conversion, validation, local API
packages/data-contracts/   Versioned schemas, shared by all components
packages/sdk-python/       Python SDK and CLI
docs/                      Architecture, data contracts, compatibility, operations
```

## Building

Requires the .NET SDK 8 for the platform-independent parts. The add-on itself
requires Windows with a licensed NinjaTrader 8 installation and is never built
with a bundled or redistributed NinjaTrader assembly.

## Contributing

Not open for contributions yet. Issues, discussions and the contribution guide
will be enabled together with the public release.

## Licence

Pending. The intended licence is Apache-2.0; `LICENSE` and `NOTICE` are added
when the licence audit closes. Until then: all rights reserved.
