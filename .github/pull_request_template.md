## What and why

<!-- One paragraph. What changes, and which problem it solves. -->

## Scope check

- [ ] Only files related to this change are staged (no blanket `git add -A`)
- [ ] No secrets, tokens, account numbers, host names or licensed market data
- [ ] No NinjaTrader or other proprietary binaries added
- [ ] No `*.parquet` / `*.ncd` / export artefacts committed

## Evidence

<!-- Command output, test names, hashes, screenshots. "Works" is not evidence. -->

```
```

## Data contract impact

- [ ] No schema change
- [ ] Schema change: version bumped, migration documented in `docs/DATA_CONTRACTS.md`

## Risk

- [ ] Read-only path
- [ ] Writes to user data (describe recovery)
- [ ] Touches order submission (requires security review, SIM matrix)

## Known limitations introduced

<!-- Everything the user will notice as missing. Left blank means "none". -->
