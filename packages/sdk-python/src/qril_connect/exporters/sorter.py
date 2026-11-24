"""An external sort for bars: bounded memory, the same bytes.

The exporter used to hold every bar before writing anything. On a year of 1-minute data that is
~500k rows and 310 MB, and it grows with the source, which is exactly the wrong shape for a tool
that runs on a trading machine next to NinjaTrader.

What replaces it: buffer a bounded number of bars, sort that buffer, write it to a *run* file, and
merge the runs afterwards. Peak memory becomes a constant; the price is temporary disk the size of
the source.

The properties this must keep, because the dataset's manifest hashes depend on them:

1. **Same order out.** The writers sort by `(contract, bar_utc_us)` with a stable sort, so two rows
   with the same key keep their source order. The merge here breaks ties by run index — runs are
   written in source order — so the merged order is the same order. A test asserts byte-identical
   output between the in-memory and the spilled path.
2. **No rounding on the way through.** Prices are stored with `repr(float)`, which round-trips
   exactly; a spool that "helpfully" formatted them would change the parquet hash.
3. **Nothing left behind.** Run files live in a directory the exporter removes in a `finally`,
   and a stale directory from a killed run is cleaned up on the next start of that dataset.
"""

from __future__ import annotations

import contextlib
import csv
import heapq
import pathlib
import shutil
import tempfile
from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..model import Bar

#: How many bars are held before the buffer is written to disk as a sorted run.
#: 200k bars is ~120 MB of Python objects; the file it produces is ~15 MB of CSV.
DEFAULT_SPOOL_ROWS = 200_000

#: Prefix of the temporary directory; `_sort` never collides with `bars/` or the manifest names.
SPOOL_PREFIX = "_sort-"

#: The fields a spool file carries. `dataset_id` and `export_job_id` are deliberately absent:
#: they are assigned after the whole source has been read (they depend on the contract set), and
#: a spool that carried them would carry two different values for two runs of the same bytes.
FIELDS = (
    "instrument",
    "contract",
    "timeframe",
    "timestamp_semantics",
    "bar_utc_us",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "is_partial",
    "session",
    "source",
)


def _key(bar: Bar) -> tuple[str, int]:
    return (bar.contract, bar.bar_utc_us)


class SortedBarSpool:
    """Bars in, bars out in `(contract, bar_utc_us)` order, with a memory ceiling.

    Usage: `add()` every bar, then `seal()` once, then iterate. `close()` (or the context
    manager) removes the run files.
    """

    def __init__(self, directory: pathlib.Path, max_rows: int = DEFAULT_SPOOL_ROWS) -> None:
        if max_rows < 1:
            raise ValueError("max_rows must be at least 1")
        self._dir = pathlib.Path(directory)
        self._max_rows = max_rows
        self._buffer: list[Bar] = []
        self._runs: list[pathlib.Path] = []
        self._sealed = False
        self.spilled = False

    # ── filling ──────────────────────────────────────────────────────────────
    def add(self, bar: Bar) -> None:
        if self._sealed:
            raise RuntimeError("spool is sealed; no more bars")
        self._buffer.append(bar)
        if len(self._buffer) >= self._max_rows:
            self._flush_run()

    def _flush_run(self) -> None:
        if not self._buffer:
            return
        self.spilled = True
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._dir / f"run-{len(self._runs):05d}.csv"
        # Stable sort: duplicates keep their source order, which is what the writers rely on.
        self._buffer.sort(key=_key)
        with path.open("w", newline="", encoding="utf-8") as handle:
            # Lists, not dicts: a DictWriter costs two dict lookups per column per row, and this
            # runs once per spilled bar. Same bytes either way.
            writer = csv.writer(handle)
            writer.writerow(FIELDS)
            for bar in self._buffer:
                writer.writerow(_as_list(bar))
        self._runs.append(path)
        self._buffer = []

    def seal(self) -> None:
        """No more bars. The last buffer becomes a run only if something was spilled before."""
        self._sealed = True
        if self.spilled:
            self._flush_run()

    # ── reading ──────────────────────────────────────────────────────────────
    def __iter__(self) -> Iterator[Bar]:
        if not self._sealed:
            self.seal()
        if not self.spilled:
            # Everything fits: identical to the in-memory exporter, and no file was ever written.
            yield from sorted(self._buffer, key=_key)
            return
        yield from self._merged()

    def _merged(self) -> Iterator[Bar]:
        handles = [path.open("r", newline="", encoding="utf-8") for path in self._runs]
        readers = [csv.reader(handle) for handle in handles]
        heap: list[tuple[str, int, int, int, list[str]]] = []
        try:
            for index, reader in enumerate(readers):
                next(reader, None)  # the header, written once per run
                row = next(reader, None)
                if row is not None:
                    heapq.heappush(heap, (row[CONTRACT], int(row[BAR_UTC_US]), index, 0, row))
            while heap:
                _contract, _stamp, index, ordinal, row = heapq.heappop(heap)
                yield _from_list(row)
                following = next(readers[index], None)
                if following is not None:
                    heapq.heappush(
                        heap,
                        (following[CONTRACT], int(following[BAR_UTC_US]), index, ordinal + 1, following),
                    )
        finally:
            for handle in handles:
                handle.close()

    # ── housekeeping ─────────────────────────────────────────────────────────
    def close(self) -> None:
        self._buffer = []
        for path in self._runs:
            path.unlink(missing_ok=True)
        self._runs = []
        if not self._dir.exists():
            return
        if self._dir.name.startswith(SPOOL_PREFIX):
            # Our own directory (created by `spool_directory`): remove it whole.
            shutil.rmtree(self._dir, ignore_errors=True)
            return
        # A caller-supplied directory is not ours to delete — but it must not keep our files.
        with contextlib.suppress(OSError):
            self._dir.rmdir()

    def __enter__(self) -> SortedBarSpool:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


#: Column positions in a run file. Named once so the writer and the reader cannot disagree.
INSTRUMENT = FIELDS.index("instrument")
CONTRACT = FIELDS.index("contract")
TIMEFRAME = FIELDS.index("timeframe")
SEMANTICS = FIELDS.index("timestamp_semantics")
BAR_UTC_US = FIELDS.index("bar_utc_us")
OPEN = FIELDS.index("open")
HIGH = FIELDS.index("high")
LOW = FIELDS.index("low")
CLOSE = FIELDS.index("close")
VOLUME = FIELDS.index("volume")
IS_PARTIAL = FIELDS.index("is_partial")
SESSION = FIELDS.index("session")
SOURCE = FIELDS.index("source")


def _as_list(bar: Bar) -> list[str | int]:
    """One bar as a run-file row, in `FIELDS` order. `repr(float)` round-trips exactly."""
    return [
        bar.instrument,
        bar.contract,
        bar.timeframe,
        bar.timestamp_semantics,
        bar.bar_utc_us,
        repr(float(bar.open)),
        repr(float(bar.high)),
        repr(float(bar.low)),
        repr(float(bar.close)),
        bar.volume,
        "1" if bar.is_partial else "",
        bar.session or "",
        bar.source,
    ]


def _from_list(row: list[str]) -> Bar:
    from ..model import Bar

    return Bar(
        instrument=row[INSTRUMENT],
        contract=row[CONTRACT],
        timeframe=row[TIMEFRAME],
        timestamp_semantics=row[SEMANTICS],
        bar_utc_us=int(row[BAR_UTC_US]),
        open=float(row[OPEN]),
        high=float(row[HIGH]),
        low=float(row[LOW]),
        close=float(row[CLOSE]),
        volume=int(row[VOLUME]),
        is_partial=row[IS_PARTIAL] == "1",
        session=row[SESSION] or None,
        source=row[SOURCE] or "",
    )


def spool_directory(parent: pathlib.Path) -> pathlib.Path:
    """A fresh directory for one export's runs, next to the dataset (same file system)."""
    parent.mkdir(parents=True, exist_ok=True)
    return pathlib.Path(tempfile.mkdtemp(prefix=SPOOL_PREFIX, dir=parent))


def clean_stale_spools(parent: pathlib.Path) -> list[str]:
    """Remove run directories a killed export left behind. Returns what was removed.

    Called at the start of an export for the same dataset. Two exports into one dataset at the
    same time were already unsupported (the manifest is one file), so this cannot delete live
    work of a well-behaved run.
    """
    removed: list[str] = []
    parent = pathlib.Path(parent)
    if not parent.exists():
        return removed
    for entry in sorted(parent.iterdir()):
        if entry.is_dir() and entry.name.startswith(SPOOL_PREFIX):
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


__all__ = [
    "DEFAULT_SPOOL_ROWS",
    "FIELDS",
    "SPOOL_PREFIX",
    "SortedBarSpool",
    "clean_stale_spools",
    "spool_directory",
]
