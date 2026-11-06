# Roadmap

No dates. Two reasons: the project has one maintainer, and a date on this page
would be a promise nobody can keep. Ordering and release gates are binding; timing
is not. Items move up only when a gate below them is closed.

Legend: `[ ]` planned · `[~]` in progress · `[x]` done · `[—]` not planned

## Now — foundation

- [x] Repository, licence, provenance, contribution and security rules (WP-01)
- [~] Extraction of the existing Core / add-on / self-test, with provenance and
      security audit (WP-02)
- [ ] Canonical data contracts v1: 13 schemas, generated types, negative tests (WP-03)
- [ ] Data source depth measured per instrument and shown before any export (WP-00)

## Release 0.1 — "Export that tells you the truth"

The first public release. Narrow on purpose.

- [ ] NT8 history bridge: job request over the named pipe, block-wise delivery (WP-04)
- [ ] Local agent: job engine, checkpoint, resume, abort, disk check (WP-05)
- [ ] CSV writer, Parquet writer, dataset manifest with SHA-256 (WP-06)
- [ ] Coverage matrix and gap classification against the session calendar,
      market breaks are not errors, unknown depth is `UNKNOWN` (WP-08)
- [ ] Local API v1 on loopback with token, read-only endpoints, OpenAPI (WP-07)
- [ ] Installer, NinjaScript import archive, uninstall, diagnostics (WP-09)
- [ ] Python quickstart and CLI against a mock server with synthetic data (WP-10)

Release gate: an export can be produced, resumed after a crash, and verified by
hash, on a fresh Windows machine, in under ten minutes — and the tool says which
part of that data it could not verify.

## After 0.1

- [ ] Execution and trade sync as a standalone export, de-duplicated (WP-12)
- [ ] Contract and rollover studio, continuous series as derived data only (WP-13)
- [ ] Control centre UI, twelve areas, dark and light (WP-14)
- [ ] Python SDK published, plus CLI parity (WP-10)
- [ ] TypeScript SDK

## Later — and only with a separate security review

- [ ] Order gateway, SIM only: account allowlist, quantity and notional limits,
      kill switch, dry run, audit trail, reconciliation (WP-15)
- [ ] Optional QRIL pairing: explicit, revocable, off by default (WP-16)

Live order submission is not on this roadmap. It requires a review that does not
exist yet.

## Not planned

- [—] Live tick streaming to external chart terminals as a core feature. The
      platform's delivery path adds tens of seconds of latency; a product that
      calls that "live" is lying. Snapshot quotes only.
- [—] Bundling or redistributing NinjaTrader binaries or market data.
- [—] Telemetry, analytics, crash reporting or any network call that is on by
      default.
- [—] A hosted cloud service for exported data.
- [—] An NCD/offline reader built on an undocumented file format, until the
      licensing question is answered in writing. If it ever ships, it ships as a
      separate optional component with its own notice — never in the core.
- [—] Paid tiers gating features that were promised as free.

## How items leave this page

An item is `[x]` only when its acceptance criterion was demonstrated — a command
output, a test name, a hash, a screenshot with a date. "Implemented" without
evidence stays `[~]`, and the pull request says what is still missing.
