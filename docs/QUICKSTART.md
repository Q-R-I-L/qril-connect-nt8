# Quickstart

Ten minutes from an empty machine to a dataset you can audit. No NinjaTrader is needed for
steps 1–3: the demo dataset is generated locally.

## 1. Install

The wheel is built from `packages/sdk-python` and is **not yet on PyPI** (publication is a
release decision, see `docs/GAP-ASSESSMENT.md` §12):

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install qril_connect-0.1.0.dev0-py3-none-any.whl
qrconnect version
qrconnect doctor
```

`doctor` states what this installation can and cannot do. It is the fastest way to answer
"is this thing working here".

## 2. See it work on synthetic data

```bash
qrconnect demo --out demo
qrconnect validate demo/with_calendar    # exit 2: three deliberate defects, named
qrconnect validate demo/no_calendar      # exit 2: same defects, completeness UNKNOWN
qrconnect validate demo/clean            # exit 0: PASS
```

Exit codes are the interface: `0` PASS, `1` usage, `2` FAIL, `3` UNKNOWN. Do not check them
through a pipe (`echo $?` would report the pipe's status, not the validator's).

## 3. Read the dataset in Python

```python
from qril_connect.io_parquet import read_bars_parquet_dir
rows = read_bars_parquet_dir("demo/clean/bars")
print(len(rows), rows[0]["contract"], rows[0]["bar_utc_us"])
```

Every timestamp is UTC microseconds; `timestamp_semantics` in the manifest says whether a bar is
stamped at its open or its close. Nothing is inferred.

## 4. Export your own NinjaTrader history

In NinjaTrader: **Tools → Historical Data Manager → Export**, one instrument and contract per
file. Then:

```bash
qrconnect depth --csv "MNQ 12-26.csv" --tz America/New_York
qrconnect export --csv "MNQ 12-26.csv" --out mnq --tz America/New_York \
                 --calendar cme-equity-index-rth-2026
qrconnect validate mnq --calendar cme-equity-index-rth-2026 --html report.html
```

- `depth` answers "what do I have" before a long export: rows, days with data, first/last day,
  rows/day per contract. Without a calendar it reports `UNKNOWN` completeness.
- `export` writes `manifest.json` **before** the first data file, with a SHA-256 per file.
- `validate` judges coverage against the session calendar; market closures are not data gaps, and
  an unknown is reported as `UNKNOWN`, never as `PASS`.

Trading-hours templates ship **inside the package** (CME equity index ETH and RTH, 2026), so the
wheel works offline. Inspect one before trusting it:

```bash
qrconnect calendar --list
qrconnect calendar cme-equity-index-rth-2026 --start 2026-11-23 --end 2026-11-30
```

A template is a claim, not a fact: `halt_at` cuts short the session that ends on a halt day, an
empty `segments` list means no session opens (half day), and a holiday that says `early_close`
without either is reported `UNKNOWN` rather than guessed.

### Is the add-on there, and what can it do?

```bash
qrconnect addon --pipe qril-connect --require history,quotes
```

It connects, reads the greeting and prints the product, the add-on version, the NT8 version, the
protocol and the `features` that build actually offers. The exit code separates three problems that
look alike from the outside: `1` not connected (nothing answered — NinjaTrader running?), `2`
incompatible (a protocol this agent does not read, or a required capability that is missing), `3`
unconfirmed (the add-on predates the feature list, so the capability cannot be confirmed — try it
instead of trusting the line).

### One price, and whether to trust it

With the add-on installed, the same pipe answers a snapshot question:

```bash
qrconnect quotes --pipe qril-connect --instrument ES --contract "ES 12-26"
```

It prints the price, when it happened, when the add-on read it, and a verdict — `FRESH`, `STALE` or
`UNKNOWN`, with exit codes 0/2/3. This is **not** a live feed and does not update itself; ask again
for another price. Bid/ask appear only when the add-on reports them — without a depth subscription
the line says "not reported" instead of showing a zero.

`--max-age` is how old the price may already have been when it was read (default 60 s). A price
stamped *after* the snapshot that carries it is `UNKNOWN`, not `FRESH`: a clock that runs backwards
cannot prove that data is current.

## 5. Long exports: queue them

```bash
qrconnect jobs submit --csv "MNQ 12-26.csv" --out mnq --tz America/New_York --calendar cme-equity-index-rth-2026.json
qrconnect jobs list
qrconnect jobs run            # one job; --max N for more
qrconnect jobs recover        # a killed worker is INTERRUPTED, not lost
qrconnect jobs resume <id>    # skips partitions whose checksum still matches
```

The queue lives in `~/.local/state/qril-connect/jobs` (`--state` or `$QRCONNECT_JOBS`), never in
the dataset.

## 6. The local API and the control centre

```bash
qrconnect agent --root .
```

`qrconnect agent` is the double-clickable form: it takes the roots from the configuration
(`qrconnect config`), opens the single-use control-centre link in your browser and stops the server
when it exits. `--no-browser` prints the link instead (a headless host is not an error).
`apps/control-center/launcher.sh` / `launcher.cmd` and the frozen `qril-connect-agent` binary are
this same command.

For a shell pipeline, `qrconnect serve` gives you the same server without the browser:

```bash
qrconnect serve . --state ~/.local/state/qril-connect/jobs
```

It prints the API address, the token file, and a **single-use link** to the control centre. Open
that link in a browser within two minutes: it exchanges the code for an `HttpOnly` cookie and
redirects to `/ui`. The API itself needs the bearer token on every path:

```bash
curl -H "Authorization: Bearer $(cat ~/.local/state/qril-connect/api-token)" http://127.0.0.1:8765/v1/datasets
```

The server binds to loopback only and refuses any other host. Its only write endpoint is
`POST /v1/jobs`, which queues an export; it takes the bearer token in the header and not the
browse cookie. Nothing here can place an order.

## 7. Agents

```bash
qrconnect mcp .     # read-only MCP over stdio: list_datasets, get_quality, get_manifest, read_bars
```

`llms.txt` and three skills live in the repository for agent hosts that read them.

## What this release does not do

No live streaming, no order routing, no `.ncd` reader, no telemetry. `qrconnect doctor` and `/ui`
both say so, and `KNOWN_LIMITATIONS.md` explains why. A dataset produced here is a file on disk
that you can hash, diff and re-validate — that is the whole product.
