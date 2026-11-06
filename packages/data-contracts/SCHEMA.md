# Data contracts

Everything that crosses a component boundary is described here: add-on → agent, agent → disk,
agent → API, dataset → research notebook. The schemas are the source of truth; prose only explains
the rules that a JSON Schema cannot express.

| Schema | File | What it describes |
|---|---|---|
| Bar | `bar.schema.json` | one OHLCV bar |
| Tick | `tick.schema.json` | one trade or quote update |
| Instrument | `instrument.schema.json` | static instrument facts |
| Contract | `contract.schema.json` | native contract plus the roll decision behind a derived series |
| Session | `session.schema.json` | trading session calendar (the only basis for judging a missing day) |
| Export manifest | `export_manifest.schema.json` | one record per export: inputs, outputs, refusals, conventions |
| Quality report | `quality_report.schema.json` | per-cell verdicts with evidence |

## Versioning

`"schema_version": "1.0.0"` is required and const in every schema. Semver applies:

- **Patch** — documentation or description only. No field changes.
- **Minor** — additive: a new optional field. Existing readers keep working.
- **Major** — anything a reader could trip over: removing or renaming a field, changing a type,
  changing the meaning of an existing field.

Every schema sets `additionalProperties: false`. That is deliberate: a producer that invents a field
gets an error instead of a dataset whose meaning nobody can reconstruct later. A new field therefore
requires a minor version bump and a reader that tolerates it.

Consumers must check `schema_version` before reading a dataset and must say what they do not
understand. A dataset whose version is unknown is `UNKNOWN`, not "probably fine".

## Time

- Every timestamp is `utc_us`: **integer** microseconds since 1970-01-01T00:00:00Z. Integers, because
  floating-point seconds lose the resolution that tick data needs and gain rounding that silently
  moves bars.
- `timestamp_semantics` is `open` or `close`. NinjaTrader stamps minute bars at the bar **close**;
  that is our default, and it is recorded per dataset, never assumed by a reader.
- Calendar days are computed in the **source timezone** (an IANA zone in the manifest), never in UTC.
  A UTC day boundary splits a futures session in half and invents a missing day every night.
- No local timestamp is ever stored as if it were UTC. The manifest carries the zone that was used,
  so a wrong zone is a visible property of the dataset, not a silent mutation.

## Verdicts, and the one rule that matters

A cell (instrument × contract × day) is `PASS`, `FAIL` or `UNKNOWN`.

- `PASS` — judged and correct.
- `FAIL` — judged and wrong, with a finding that carries evidence.
- `UNKNOWN` — **not judged**. Either expected, impossible to decide, or outside what the tool can see.

**Unknown completeness is never reported as `PASS`.** Without a session calendar, "every day you have
is fine" is a statement about presence only; the dataset verdict stays `UNKNOWN` and says so.

### Wire flags vs. report verdicts

The add-on reports transport state with four flags — `ok`, `stale`, `partial`, `gap`. Those describe
one delivered block, not a dataset. They map into report verdicts like this:

| Wire flag | Report consequence |
|---|---|
| `ok` | contributes to `PASS` |
| `stale` | finding `STALE_BLOCK`, cell may still `PASS` if derived from a fresh reference |
| `partial` | `is_partial: true` on the bar; cell `UNKNOWN` unless the calendar explains it |
| `gap` | finding `SESSION_GAP`; cell `FAIL` or `UNKNOWN` depending on the calendar |

No wire flag ever turns into `PASS` by itself. A flag that cannot be interpreted is `UNKNOWN`.

## Invariants a JSON Schema cannot express

The validator enforces these; a schema cannot:

1. `high >= max(open, close)` and `low <= min(open, close)` and `high >= low`.
2. Timestamps strictly increase within a dataset file (equal timestamps are duplicates, not ties).
3. Duplicate identity is `(contract, bar_utc_us)` for bars. Two bars with the same time and
   different prices are a defect, not a tie to break. For ticks the identity is an **exact repeat**
   of `(contract, price_type, utc_us, price, volume)`: several trades legitimately share one
   microsecond with different prices or sizes, so a timestamp alone does not make a duplicate.
   When the source provides a `sequence`, a repeated sequence within the same session day is also
   a duplicate — sequence numbering may restart per session, and a restart is not a duplicate.
4. A bar's session alignment matches the calendar for that day, within one timeframe. An exact
   one-hour deviation after a DST change means the timestamps were stamped with a fixed UTC offset.
5. `volume >= 0`, prices `> 0`, `tick_size > 0`.

## What is never written

- A derived continuous series is never written into `contract`. `contract` names a native contract;
  continuous data is a separate dataset with `is_continuous: true`, `raw_source` and `roll_utc_us`.
- No invented values. A field the source did not report is `null` (or `UNKNOWN`) with a reason, never
  a plausible default. `sequence: 0` is a claim; `sequence: null` is honesty.
- No market data in the repository. Fixtures are synthetic or generated; a user's own data stays local.
- No back-adjusted prices unless `back_adjusted: true` **and** the raw series also exists.

## Manifest obligations

Every export writes `manifest.json`. Without it the export does not exist:

- `files[]` with `sha256`, `rows`, bounds — recomputable by anyone (`qrconnect manifest <dataset>`).
- `counts.source_rows` may be `null` when the source cannot be counted without trusting the export;
  `rejected_rows` records what was refused, so nothing disappears silently.
- `requested_period` — coverage is judged against what was asked for, otherwise days missing at the
  edges of the export are invisible.
- `coverage.calendar` — `null` means missing days are `UNKNOWN`, not absent from the report.
