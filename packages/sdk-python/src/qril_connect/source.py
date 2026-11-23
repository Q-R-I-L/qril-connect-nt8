"""Reading a source file: one place, one delimiter decision.

The job engine and the CLI must read a source the same way, or a queued export and a direct
`qrconnect export` would disagree about what the file contains. Semicolon-separated files are
accepted because NinjaTrader's own exporter uses the locale's list separator and a German
Windows writes `;` — detecting it here is cheaper than teaching every user about `--sep`.
"""

from __future__ import annotations

import csv
import pathlib
from collections.abc import Iterator
from typing import Any


def delimiter_of(sample: str) -> str:
    """Pick the list separator from a header line. Ties go to the comma."""
    return ";" if sample.count(";") > sample.count(",") else ","


def iter_csv(path: pathlib.Path | str) -> Iterator[dict[str, Any]]:
    """Stream the source CSV. Never materialised as a list: memory is the bars/ticks only."""
    with pathlib.Path(path).open(encoding="utf-8-sig", newline="") as handle:
        sample = handle.readline()
        handle.seek(0)
        yield from csv.DictReader(handle, delimiter=delimiter_of(sample))


def header_of(path: pathlib.Path | str) -> list[str]:
    """Column names of the first line, without reading the file twice into memory."""
    with pathlib.Path(path).open(encoding="utf-8-sig", newline="") as handle:
        sample = handle.readline()
        handle.seek(0)
        return [name.strip() for name in next(csv.reader(handle, delimiter=delimiter_of(sample)), [])]


__all__ = ["delimiter_of", "header_of", "iter_csv"]
