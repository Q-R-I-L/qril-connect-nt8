"""The local control centre: server-rendered pages over the read-only API.

It reads; it never writes a setting, a dataset or an order. The API it sits on is
`qril_connect.api` (the local gateway), and the pages take their numbers from the same functions
the JSON API answers with.
"""

from __future__ import annotations

from .ui import NAV, orders_page

__all__ = ["NAV", "orders_page"]
