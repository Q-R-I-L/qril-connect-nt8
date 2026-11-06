---
name: qrconnect-validate
description: Judge a market-data dataset and report PASS, FAIL or UNKNOWN with evidence, instead of asserting that the data is fine.
license: Apache-2.0
metadata:
  hermes:
    tags: [qrconnect, data-quality, coverage, gaps, duplicates, dst]
---

# Validate a dataset with `qrconnect`

Use this before any research run that depends on history being complete: a strategy result
on a dataset with a missing week is not a strategy result.

## Run it

```bash
qrconnect validate dataset/ --calendar calendar.json --tz America/New_York \
  --json report.json --html report.html
```

Writes `quality_report.json` into the dataset by default. Exit code: `0` PASS, `2` FAIL,
`3` UNKNOWN, `1` usage.

## How to read a verdict

| verdict | meaning | what to do |
|---|---|---|
| `PASS` | every judged cell is present and consistent | state it *with* the calendar name and the period |
| `FAIL` | at least one error finding | quote the finding code, contract and day; do not soften it |
| `UNKNOWN` | nothing failed, but completeness could not be judged | never present as `PASS` |

**`UNKNOWN` is a result, not a failure of the tool.** It appears when no session calendar was
supplied or no requested period is known: the tool can see rows, but cannot know whether a
Tuesday session should have existed.

## Findings you will meet

| code | meaning |
|---|---|
| `MISSING_DAY` | calendar expects a session, no bars |
| `DUPLICATE_RECORD` | one finding per day, with the timestamp range — not one per row |
| `TIME_SHIFT_DST` | whole session shifted by 60 min after a DST change (fixed-offset stamping) |
| `OUTSIDE_SESSION` | session alignment off at open or close by another amount |
| `SESSION_GAP` | roughly half or more of the expected bars are missing |
| `OHLC_INCONSISTENT`, `ZERO_PRICE`, `NEGATIVE_VOLUME` | record-level defects |
| `UNEXPECTED_DAY` | bars on a day the calendar marks closed |
| `CALENDAR_MISSING`, `COVERAGE_UNKNOWN` | completeness was not judgeable |

A market closure is **not** a gap: a closed day is `expected=optional` and `PASS` with reason
"market closed per calendar".

## Rules

1. Every finding carries evidence (contract, day, UTC timestamp, expected value). Quote it.
2. Do not "fix" a report by re-running without `--calendar`; that downgrades the verdict to
   `UNKNOWN` rather than improving the data.
3. A dataset whose manifest checksum no longer matches is reported as an error — that means the
   files changed after the export, and the report below it is meaningless.
4. Summarise as: verdict, calendar, period, cells (pass/fail/unknown), finding count, then the
   first findings verbatim. Never summarise a `FAIL` as "mostly fine".
