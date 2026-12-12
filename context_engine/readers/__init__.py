"""Readers: read-only access to live data that memory points to (a warehouse, an app's database).

Memory keeps what happened and why; the live databases keep the figures. A reader answers ``fetch``
and ``query`` tools and runs scorecard measures (``core.measures``), always inside a read-only
transaction with a statement timeout and a row cap.

Not built yet: the pluggable SQL reader is a later step. This package holds the interface it will meet.
"""

from __future__ import annotations


class Reader:
    """One read-only source, named in configuration (``reader: warehouse`` in a measure)."""

    name: str = ""

    def describe(self, schema=None, table=None) -> list:
        """The tables and columns this reader may read."""
        raise NotImplementedError

    def query(self, sql, params=None, max_rows=200, timeout_ms=30000) -> dict:
        """One SELECT, read-only. Returns {'columns': [...], 'rows': [...], 'truncated': bool}."""
        raise NotImplementedError

    def daily_series(self, measure, start, end) -> list:
        """[(day, value)] for one measure (core.measures.Measure) between two dates."""
        raise NotImplementedError
