# Benchmark

Reproduce it before you trust it:

```bash
pip install "./packages/sdk-python[dev]"
python benchmarks/benchmark.py --rows 500000                    # human-readable
python benchmarks/benchmark.py --rows 500000 --json             # machine-readable
python benchmarks/benchmark.py --rows 1000000 --buffer-rows 200000  # the spilled path
```

The script builds synthetic 1-minute bars (390 per session, weekdays), writes them as CSV,
exports them through the real pipeline, validates the result and re-hashes every partition.
No market data, no NinjaTrader, no network.

## Measured result — 2026-11-06, `0.1.0.dev0`

| | |
|---|---|
| Rows | 500,000 (1 instrument, 1 contract, 1,283 day-partitions) |
| Input | CSV, 34.0 MB |
| Output | Parquet, 11.2 MB (1,283 files, zstd) |
| Export | **31.7 s** — 15,795 rows/s, including manifest, checkpoint and quality report |
| Validate | **27.6 s** — 18,134 rows/s over the same 1,283 files |
| SHA-256 of all partitions | 0.14 s (79 MB/s) |
| Peak RSS | 711 MB in the script, 636 MB for `qrconnect export` alone on the same CSV |
| Machine | Linux 6.8 (container), 6 vCPU AMD EPYC, Python 3.11.16, pyarrow 25.0.1 |
| Verdict reported | `UNKNOWN` — correct, the run supplies no session calendar |

## Measured result — 2026-11-23, after the streaming validator

Same script, same workload, one machine later; the row above stays because a number is only true
for the machine it was measured on.

| | |
|---|---|
| Rows | 500,000 (1 instrument, 1 contract, 1,283 day-partitions) |
| Input | CSV, 34.0 MB |
| Output | Parquet, 11.2 MB (1,283 files, zstd), first partition `70638aed…` — unchanged by this work |
| Export | **20.7 s** — 24,134 rows/s, including manifest, checkpoint and quality report |
| Validate | **17.3 s** — 28,877 rows/s over the same 1,283 files |
| Peak RSS (script) | **321 MB**, down from 711 MB |
| Peak RSS, `qrconnect export` alone | **310 MB** (was 636 MB) |
| Peak RSS, `qrconnect validate` alone | **92.6 MB** — and 89.4 MB at 150,000 bars, so it no longer follows the row count |
| Machine | Linux 6.8, 6 vCPU, Python 3.14.9, pyarrow 26.0.1 |

Like-for-like on one fixed input (identical CSV checksum and identical partition hashes):

| | before | after |
|---|---|---|
| `qrconnect validate`, 150,000 bars | 245.2 MB / 6.5 s | 89.4 MB / 4.8 s |
| `qrconnect export`, 150,000 bars | 218.5 MB / 9.7 s | 140.4 MB / 5.8 s |

## Measured result — 2026-11-24, after the external sort

Same script, same workload, the parent commit (`5d730c1`) next to this branch, both measured with
`/usr/bin/time -v` on one process, identical source checksum
(`1dbe8ca4…`), and — the point of the exercise — **identical partition hashes**:

| 500,000 rows | before (`5d730c1`) | after |
|---|---|---|
| Peak RSS, `qrconnect export` | 314 MB | **171 MB** |
| Export | 29.2 s | 28.4 s |
| SHA-256 over all partitions | `75773e3d…` | `75773e3d…` (same) |

And the property that was the goal — the peak no longer follows the row count:

| 1,000,000 rows (68 MB CSV) | before | after |
|---|---|---|
| Peak RSS, `qrconnect export` | 561 MB | **171 MB** |
| Export | 39.8 s | 50.1 s |

Peak RSS is the same 171 MB at half a million and at a million rows (buffer 200,000 bars, five
sorted runs at 1M). The temporary price is disk the size of the source while the run lasts; the
run directory is removed in a `finally`, including on `Ctrl-C`.

The time cost is real and belongs in the table: at 1M rows the spilled path is ~26 % slower than
holding everything, and at 500k it is within noise. `--buffer-rows` on `benchmark.py` reproduces
both cases; `ExportRequest(sort_buffer_rows=…)` is the same knob in code.

## What this does and does not say

**It says:** the pipeline writes and re-reads half a million bars in about a minute, its
checksums are cheap, and its output is deterministic — two runs produce identical partition
hashes (asserted in `tests/test_export.py`, not only measured here).

**It does not say:**

- Anything about a Windows trading host with a live NinjaTrader instance.
- Anything about multi-instrument or multi-year workloads. Memory no longer follows the row
  count (171 MB at 500k and at 1M), but the *number of partitions* still costs: each one is a
  Parquet file with its own footer. A decade of ticks would hit the per-file overhead first.
- Anything about a cold disk. This is warm-cache local storage.
- Anything about correctness. A fast wrong export is still wrong; correctness is `qrconnect
  verify` against a second export, plus the quality report.

## Reading the numbers

Per-partition cost dominates: 1,283 files of 390 rows each means ~23 ms per partition, most of
it Parquet file overhead (footer, dictionary setup, zstd frame). One file per day per contract
is the layout the data contract requires — a research tool wants day granularity, and it makes
resume, coverage and verification comprehensible. If you export years of tick data, expect the
per-file overhead to matter more than the row throughput, and measure your own case.

Memory: the 500k-row export used to peak at 965 MB because the raw row dicts, the bars and the
report rows were alive at the same time. Streaming the CSV and releasing the bars before the report
brought that to 636 MB (−34 %); streaming the validator and folding partitions during the write took
it to 314 MB; the external sort takes it to 171 MB and stops it following the row count. Every one
of those steps kept the partition hashes identical — that is the acceptance test, not the
percentage.

Validation cost is dominated by re-reading the partitions, which is why the exporter folds each
partition while it is still in memory and never reads its own output back; `benchmark.py`
deliberately measures the colder path (`qrconnect validate` on an existing dataset).
