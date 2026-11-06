"""QRIL Connect — NinjaTrader history to research-ready parquet, with an auditable quality report.

The package is deliberately small: a decoder, a deterministic writer, a validator and a
read-only API. Everything it claims about a dataset is either measured at export time or
marked UNKNOWN. Unknown completeness is never reported as PASS.
"""

from __future__ import annotations

from .model import RULESET_VERSION, SCHEMA_VERSION, TOOL_VERSION

__version__ = TOOL_VERSION
__all__ = ["__version__", "SCHEMA_VERSION", "RULESET_VERSION", "TOOL_VERSION"]
