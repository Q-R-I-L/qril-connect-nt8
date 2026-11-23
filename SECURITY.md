# Security Policy

## Reporting a vulnerability

Do not open a public issue for security problems.

Until the public reporting channel is announced, report privately to the
maintainer who gave you access to this repository. A dedicated address
(e.g. `security@…`) and a published PGP key are part of the release gate and
will be added here before the first public release.

Please include: affected component and version, reproduction steps, and the
impact you observed. We acknowledge within 5 working days.

## What this project handles

This project touches three things that need care:

1. **Trading accounts.** Read access to accounts, positions and executions.
   Order submission is disabled by default and gated behind a separate
   security review.
2. **Market data.** Data licensed to the user, not to this project. Nothing in
   this repo ships market data; test fixtures are synthetic.
3. **Local credentials.** The local API binds to loopback only and requires a
   token. Secrets are never logged.

## The optional QRIL connection

Off by default, and members only. A fresh install holds no endpoint and no token, and no command
contacts a QRIL installation. `qrconnect pair adopt` requires a registered account id, accepts only
`qril.io` (or a subdomain) over https, and stores the token supplied out of band in the user state
directory (mode 600) with an expiry and scopes from an allowlist that contains `datasets:read` only —
a token that could move money cannot be stored here. `qril-prepare` refuses without an active member
pairing, so the DataVault path cannot be used by an unpaired installation. `pair status` prints a fingerprint, never the value.
`pair revoke` deletes the record without a network and states that the server was not notified.
Uploading is a separate act (`qril-prepare` writes a staging directory and sends nothing).

## Never in this repository

- Access tokens, API keys, private keys, account numbers
- NinjaTrader assemblies or any proprietary third-party binary
- Licensed market data
- Internal infrastructure names, hosts or configuration
