"""Postgres connections."""

from __future__ import annotations

import psycopg
from psycopg.rows import dict_row, tuple_row


def connect(url, dict_rows=True):
    if not url:
        raise RuntimeError("No database is configured: set DATABASE_URL (or CONTEXT_DATABASE_URL)")
    # Prepared statements break transaction-mode poolers (PgBouncer, Supavisor).
    return psycopg.connect(url, connect_timeout=30, prepare_threshold=None,
                           row_factory=dict_row if dict_rows else tuple_row)
