# QRIL Connect for NinjaTrader 8

Open-source bridge between NinjaTrader 8 and external research tooling.

**Status: pre-release (`0.1.0.dev0`). Not announced, not supported, not ready for use.**
The Python data core works today and is tested; the NinjaTrader add-on is not part of this release.
Do not redistribute this repository or build artefacts taken from it.

## What works today

```bash
pip install qril-connect
qrconnect demo --out demo
qrconnect validate demo/with_calendar     # FAIL, three named defects
qrconnect validate demo/clean             # PASS, zero findings
qrconnect validate demo/no_calendar       # coverage UNKNOWN, never PASS
```

Deterministic Parquet output, a manifest with SHA-256 per file, a coverage matrix whose verdicts are
`PASS` / `FAIL` / `UNKNOWN` with evidence, a reference comparison against an independent NinjaTrader
export, and a read-only loopback API. See `packages/sdk-python/README.md`.

Not in this release: the add-on, the `.ncd` reader, the job engine, the installer, any order
submission. See `ROADMAP.md`; nothing here is silently implied.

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
apps/local-agent/          Local agent: the Python package, packaged as one executable
packages/data-contracts/   Versioned schemas, shared by all components
packages/sdk-python/       Python core, SDK and CLI (`qril-connect`, `qrconnect`)
docs/                      Architecture, data contracts, compatibility, operations
```

## Building

The Python core needs Python 3.10+ and `pyarrow`:

```bash
pip install -e "packages/sdk-python[dev]"
pytest packages/sdk-python
```

The add-on requires the .NET SDK 8 and a licensed Windows installation of NinjaTrader 8, and is never
built with a bundled or redistributed NinjaTrader assembly.

## Contributing

Not open for contributions yet. Issues, discussions and the contribution guide
will be enabled together with the public release.

## Licence

Apache-2.0 (`LICENSE`). `NOTICE` records what the licence does not cover: NinjaTrader assemblies and
market data are never distributed here. Code provenance, including the external designs that were
studied and the result of the comparison, is in `PROVENANCE.md`.
