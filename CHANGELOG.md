# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versioning: [Semantic Versioning](https://semver.org/). Dates are release dates;
entries under *Unreleased* are on `main` but not published.

## [Unreleased]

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
