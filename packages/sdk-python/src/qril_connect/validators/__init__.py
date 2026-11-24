"""Validators: what reads a dataset back and judges it.

`quality` is the coverage matrix and the verdict, `rules` the finding registry (a contract: a code
that is not registered cannot be emitted), `report` the self-contained HTML. Nothing here writes
data — a validator that could repair what it found would stop being evidence.
"""

from __future__ import annotations

from .quality import render_text, validate_dataset
from .report import render_html
from .rules import RULES, RULESET_VERSION, describe

__all__ = [
    "RULES",
    "RULESET_VERSION",
    "describe",
    "render_html",
    "render_text",
    "validate_dataset",
]
