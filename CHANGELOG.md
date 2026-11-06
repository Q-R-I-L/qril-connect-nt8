# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versioning: [Semantic Versioning](https://semver.org/). Dates are release dates;
entries under *Unreleased* are on `main` but not published.

## [Unreleased]

### Added — Python data core (0.1.0.dev0)

The research half of the product, runnable today without NinjaTrader:

- `packages/sdk-python`: `qril-connect` package and `qrconnect` CLI — deterministic Parquet writer,
  export manifest with SHA-256 per file, coverage matrix with `PASS`/`FAIL`/`UNKNOWN` verdicts and
  evidence, reference comparison against an independent NinjaTrader export, read-only loopback API
  with an OpenAPI description, synthetic demo dataset with three deliberate defects.
- `packages/data-contracts`: seven versioned JSON schemas plus `SCHEMA.md`, including the rules a
  schema cannot express (OHLC bounds, duplicate identity, session alignment, DST shifts).
- Exit codes as an interface: `0` PASS, `1` usage, `2` FAIL, `3` UNKNOWN.
- Tests run on Linux, macOS and Windows in CI; the demo's three defects are asserted exactly.
- Architecture decision recorded: the local agent is this Python package, bundled as one executable,
  rather than a second implementation in .NET (`ARCHITECTURE.md`, `apps/local-agent/README.md`).

### Fixed

- CI no longer fails on `main` for a missing project: the .NET job checks whether the extracted core
  is on the ref and reports a warning instead of a false red build.
- `README.md` no longer says the licence is pending while `LICENSE` (Apache-2.0) is in the tree.

### Added — WP-01, repository governance
- Licence set to Apache-2.0 (`LICENSE`), with `NOTICE` drawing the boundary to
  NinjaTrader binaries and market data.
- `PROVENANCE.md`: origin and rights chain per file, including the checked
  external influences and the result of the code comparison.
- `THIRD_PARTY_NOTICES.md`: build-time and host-provided dependencies.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `SUPPORT.md`,
  `ROADMAP.md`, `ARCHITECTURE.md`, `COMPATIBILITY.md`.
- Pull request template with scope, secret and data-contract checks.
- Issue templates, CI skeleton (build + self-test + secret scan, no publishing),
  `gitleaks` configuration, `.gitattributes`, `.editorconfig`.

### Added — WP-02, extraction
- Core library, NinjaTrader add-on and the self-test project extracted into this
  repository, with the provenance and security audit recorded in
  `docs/audit/WP-02-EXTRACTION-AUDIT.md`.

### Not included (deliberately, see ROADMAP)
- No historical data export yet. No local agent. No API. No installer.
- No order submission in any public build.

## [0.0.0] — 2026-11-06
- Repository bootstrap: README, SECURITY, GitHub connection notes, branch
  protection script. No code.
