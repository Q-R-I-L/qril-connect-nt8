---
name: qrconnect-export
description: Export NinjaTrader futures history to partitioned Parquet or CSV with an auditable manifest, without NinjaTrader running.
license: Apache-2.0
metadata:
  hermes:
    tags: [qrconnect, parquet, futures, ninjatrader, data-export]
---

# Export a futures dataset with `qrconnect`

Use this when the task is "get NT8 history into Parquet/CSV that a research tool can trust".

## What you need first

- Python 3.10+ and `pip install qril-connect` (only runtime dependency: `pyarrow`).
- A source with at least: `instrument, contract, open, high, low, close, volume` and either
  `bar_utc_us` (UTC microseconds) or a local `time` column plus `--tz <IANA zone>`.

## Run it

```bash
# one instrument per run, per the contract
qrconnect export \
  --csv source.csv \
  --out dataset/ \
  --tz America/New_York \
  --calendar calendar.json \
  --start 2026-09-01 --end 2026-10-31 \
  --format parquet          # or csv, or parquet,csv
```

For ticks add `--kind tick` and give the source a `price_type` column (`last`, `bid`, `ask`);
each row then needs `price` and `volume`, and `sequence` if the source has one. Ticks are
judged separately: a duplicate is an exact repeat of time+price+volume, not a shared timestamp.

`--calendar` is optional, but without it coverage is `UNKNOWN` (see the validate skill).
`--start/--end` are required for coverage to notice a missing first or last day.

## What appears on disk

```
dataset/bars/<instrument>/<contract>/<YYYYMMDD>.parquet
dataset/manifest.json          # written BEFORE the first data file
dataset/checkpoint.json        # resumable progress
dataset/quality_report.json
```

## Rules that are not negotiable

1. **Never pass `--tz UTC` to silence a warning** for a source that holds local wall-clock
   times. That is precisely the defect the tool exists to prevent; `qrconnect` refuses instead.
2. **Two runs of the same input are byte-identical.** If a hash differs, something changed in
   the input or the tool version — investigate, do not "re-export until it matches".
3. **An interrupted run is `PARTIAL`**, in the manifest, and has no `quality_report.json`.
   Continue with the same command plus `--resume`; already-written partitions are skipped
   only when their checksum still matches.
4. **One instrument per export.** A source mixing instruments is refused, because a partition's
   identity would be ambiguous.
5. Do not delete `manifest.json` to "clean up": a dataset without a manifest is not auditable,
   and `qrconnect` refuses to write into such a directory.

## Exit codes

| code | meaning |
|---|---|
| 0 | export complete, coverage judged PASS |
| 1 | usage error (bad flag, missing tz, mixed instruments) |
| 2 | FAIL — data defects found |
| 3 | UNKNOWN — export complete, completeness not judgeable (usually: no calendar) |

Report the code, the `dataset_id`, the `export_status` and the verdict — never just "done".
