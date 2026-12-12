"""Read-only access to the live databases memory points to. Only the interface exists so far.

Memory keeps what happened and why; the live databases keep the figures.
"""

from __future__ import annotations


class Reader:
    """One read-only source, named by a measure (``reader: warehouse``)."""

    name: str = ""

    def describe(self, schema=None, table=None) -> list:
        raise NotImplementedError

    def query(self, sql, params=None, max_rows=200, timeout_ms=30000) -> dict:
        """One SELECT, read-only. Returns {'columns': [...], 'rows': [...], 'truncated': bool}."""
        raise NotImplementedError

    def daily_series(self, measure, start, end) -> list:
        """[(day, value)] for one measure (core.measures.Measure) between two dates."""
        raise NotImplementedError
