# Examples

Working code, run against data this repository generates itself. Nothing here needs NinjaTrader,
a broker account or a network: `qrconnect demo` writes three synthetic datasets, and every example
runs on those.

| Example | What it shows | Needs |
|---|---|---|
| [`python/read_dataset.py`](python/read_dataset.py) | Read an export with `pyarrow`: the manifest as index, the day grouping from the timestamp rather than the file name | `pyarrow` |
| [`python/import_own_csv.py`](python/import_own_csv.py) | Import a foreign CSV through the library: map the columns, refuse to guess the timezone, never default a price | `pyarrow` |
| [`python/api_client.py`](python/api_client.py) | Talk to the local API with `urllib`: bearer header, paging on `next_after`, error answers read as answers | a running `qrconnect serve` |
| [`notebooks/quickstart.ipynb`](notebooks/quickstart.ipynb) | The same in a notebook, with `pandas` optional and the quality report as a file | `pyarrow`, optionally `pandas` |
| [`typescript/read_ticks.mjs`](typescript/read_ticks.mjs) | The JavaScript client: token in the header, `iterateTicks` following the cursor | Node ≥ 22, a running `qrconnect serve` |

```bash
python -m venv .venv && . .venv/bin/activate
pip install "qril-connect @ ./packages/sdk-python"
qrconnect demo --out demo

python examples/python/read_dataset.py demo/with_calendar
python examples/python/import_own_csv.py demo/with_calendar/source/source.csv \
    --out imported --tz America/New_York
```

For the two API examples, start the server in another terminal and read the token path it prints:

```bash
qrconnect serve demo --port 8765           # prints a single-use link and the token file
python examples/python/api_client.py --dataset with_calendar
node examples/typescript/read_ticks.mjs --dataset with_calendar
```

Two rules the examples follow, because the product does:

- **The token never travels in a URL.** It goes in an `Authorization` header. A token in a query
  string ends up in a shell history, a proxy log and a screenshot.
- **A missing value is not a zero.** Where an example has no number, it prints `—` and says why.
  `UNKNOWN` quality is an answer; an empty cell filled with `0` is not.

The examples are executed by the test suite (`tests/test_examples.py`), so a broken one fails the
build instead of sitting in the tree looking correct.
