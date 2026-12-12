"""Postgres connections. Works with any Postgres 13+: plain, Supabase (direct or through its pooler),
Neon, RDS. Prepared statements are off so transaction-mode poolers (PgBouncer, Supavisor) work."""

from __future__ import annotations


def connect(url, autocommit=False, dict_rows=True, timeout=30):
    import psycopg
    from psycopg.rows import dict_row

    if not url:
        raise RuntimeError("No database is configured: set DATABASE_URL (or CONTEXT_DATABASE_URL)")
    kwargs = {"autocommit": autocommit, "connect_timeout": timeout, "prepare_threshold": None}
    if dict_rows:
        kwargs["row_factory"] = dict_row
    return psycopg.connect(url, **kwargs)
