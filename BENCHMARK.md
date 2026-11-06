# Benchmark

Reproduce it before you trust it:

```bash
pip install "./packages/sdk-python[dev]"
python benchmarks/benchmark.py --rows 500000          # human-readable
python benchmarks/benchmark.py --rows 500000 --json   # machine-readable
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

## What this does and does not say

**It says:** the pipeline writes and re-reads half a million bars in about a minute, its
checksums are cheap, and its output is deterministic — two runs produce identical partition
hashes (asserted in `tests/test_export.py`, not only measured here).

**It does not say:**

- Anything about a Windows trading host with a live NinjaTrader instance.
- Anything about multi-instrument or multi-year workloads. Memory is proportional to the input:
  ≈ 1.3 KB per row measured end-to-end (636 MB for 500,000 bars). The source is streamed — raw
  CSV rows are never held — but the bars and then the report rows are, and the report pass is now
  the largest single block (681 MB on its own before the fix, 636 MB after it). A decade of ticks
  needs a streaming *validator*, not just a streaming reader; that is future work.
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
report rows were alive at the same time. Reading the CSV as a stream and releasing the bars before
the report is built brought that to 636 MB (−34 %) with byte-identical partitions. The remaining
block is the report's own row list, which is why streaming validation is the next step.

Validation cost is dominated by re-reading the partitions. When the exporter validates its own
output it passes the rows in memory and skips that second read — `benchmark.py` deliberately
measures the colder path (`qrconnect validate` on an existing dataset).
