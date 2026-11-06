---
name: qrconnect-dataset
description: Turn a qrconnect dataset into a research-ready or continuous futures series, and prove the source was not modified.
license: Apache-2.0
metadata:
  hermes:
    tags: [qrconnect, continuous-contract, rollover, research, provenance]
---

# Move a dataset: continuous series, reference check, agent access

Use this when the data already exists as a `qrconnect` dataset and the task is to make it
usable — roll contracts into a series, compare it with a second export, or hand it to an
agent.

## 1. Continuous series

```bash
qrconnect continuous dataset/ --out derived/ --rule volume --tz America/New_York
qrconnect continuous dataset/ --out derived/ --rule calendar --roll-days 5 \
  --contracts contracts.json --tz America/New_York
```

`contracts.json` is required for `--rule calendar`: `[{"contract": "MNQ 12-26", "expiry": "2026-12-18"}]`.
The tool refuses to invent expiries — an invented expiry produces a series nobody can audit.

What the derived series guarantees:

- **Never back-adjusted.** Prices are the prices that traded; the gap at a roll stays visible.
- **The source is not touched.** Its partition checksums are unchanged afterwards (tested).
- **Forward-only.** A roll never returns to an earlier contract, and it happens at a day
  boundary, never mid-session.
- **Every row names the contract that traded** in the `contract` column, and the manifest
  records each roll with the volumes or the expiry that decided it.

## 2. Reference comparison ("is my export right?")

```bash
qrconnect verify dataset/ --reference ninjatrader-export.csv --tz America/New_York
```

Classifies every difference: `TICK_MISMATCH`, `PRICE_DIFF`, `TIME_SHIFT`, `MISSING_BAR`,
`EXTRA_BAR`, `VOLUME_DIFF`. A non-zero best offset means the timestamps were stamped in the
wrong zone; fix the zone, do not shift the data.

## 3. Hand it to an agent or another program

```bash
qrconnect serve dataset-root/ --port 8765   # read-only HTTP, loopback only
qrconnect mcp dataset-root/                 # read-only MCP over stdio
```

MCP tools: `list_datasets`, `get_quality`, `get_manifest`, `read_bars` (capped, no path
arguments). There is no write tool and no order tool anywhere in this package.

## Rules

1. A derived series gets **its own directory**; writing over the source is refused.
2. Never merge a historical dataset and a live feed into one series without a compatibility
   check — different sources, different timestamp semantics.
3. When you report a derived series, give: rule, roll dates with from/to, row count,
   `back_adjusted: false`, and the source dataset id.
4. `qrconnect manifest dataset/` after any move or copy: content-addressed checksums are
   the only cheap proof that what you hand over is what was exported.
