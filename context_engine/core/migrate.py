"""Creates and updates the engine's schema. Safe to run any number of times.

    context-engine migrate                       # the schema named by CONTEXT_DB_SCHEMA (default: context)
    context-engine migrate --grant-to app_role   # also let an existing, separate login use it

It needs rights on its own schema only: if the schema exists and the login owns it (or may create in
it), no database-wide privilege is used. Migrations are SQL files with a ``{schema}`` placeholder:
the core's, then those of each enabled connector that ships its own. Each file runs once; what ran is
kept in ``<schema>.schema_migrations``. Everything runs in one transaction: a failure changes nothing.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .db import connect

log = logging.getLogger("context_engine.migrate")
CORE_MIGRATIONS = Path(__file__).resolve().parent / "migrations"
_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


@dataclass(frozen=True)
class Migration:
    id: str          # 'core/001-core.sql', 'connector/<name>/001-x.sql'
    sql: str

    @property
    def checksum(self):
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def migrations_in(folder, prefix):
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return [Migration(f"{prefix}/{path.name}", path.read_text(encoding="utf-8"))
            for path in sorted(folder.glob("*.sql"))]


def all_migrations(connector_dirs=()):
    """The core's migrations, then each connector's, in name order within each."""
    found = migrations_in(CORE_MIGRATIONS, "core")
    for name, folder in sorted(connector_dirs):
        found += migrations_in(folder, f"connector/{name}")
    return found


def render(sql, schema):
    return sql.format(schema=schema)


def migrate(url, schema="context", migrations=None, grant_to=None, out=print):
    """Applies what has not run yet. Returns the ids applied."""
    if not _ROLE.match(schema):
        raise ValueError(f"bad schema name {schema!r}")
    if grant_to and not _ROLE.match(grant_to):
        raise ValueError(f"bad role name {grant_to!r}")
    migrations = all_migrations() if migrations is None else migrations
    applied_now = []
    with connect(url, dict_rows=False) as conn:
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"context-engine-migrate:{schema}",))
        cur.execute("SELECT nspowner::regrole::text = current_user FROM pg_namespace WHERE nspname = %s", (schema,))
        row = cur.fetchone()
        if row is None:
            cur.execute(f"CREATE SCHEMA {schema}")
            owns = True
            out(f"Created schema {schema}.")
        else:
            owns = bool(row[0])
        cur.execute(f"""CREATE TABLE IF NOT EXISTS {schema}.schema_migrations (
                          id text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())""")
        cur.execute(f"SELECT id, checksum FROM {schema}.schema_migrations")
        done = dict(cur.fetchall())
        for migration in migrations:
            if migration.id in done:
                if done[migration.id] != migration.checksum:
                    log.warning("%s changed after it was applied; it is not run again. Add a new file instead.", migration.id)
                continue
            cur.execute(render(migration.sql, schema))
            cur.execute(f"INSERT INTO {schema}.schema_migrations (id, checksum) VALUES (%s, %s)",
                        (migration.id, migration.checksum))
            applied_now.append(migration.id)
        _harden(cur, schema, owns)
        if grant_to:
            _grant(cur, schema, grant_to)
        conn.commit()
    out(f"Schema {schema} is up to date" + (f"; applied {', '.join(applied_now)}." if applied_now else "; nothing to apply."))
    return applied_now


def _harden(cur, schema, owns):
    """Row-level security on every table the login owns, and on Supabase, the public API roles kept out."""
    cur.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = %s AND c.relkind = 'r' AND pg_get_userbyid(c.relowner) = current_user""", (schema,))
    for (table,) in cur.fetchall():
        cur.execute(f'ALTER TABLE {schema}."{table}" ENABLE ROW LEVEL SECURITY')
    if owns:
        cur.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
        for (api_role,) in cur.fetchall():
            cur.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {api_role}")
            cur.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {api_role}")


def _grant(cur, schema, role):
    """Lets a separate, existing login read and write the engine's tables (no DELETE)."""
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    if not cur.fetchone():
        raise SystemExit(f"Role {role} does not exist; create it first (the engine never creates logins).")
    cur.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
    cur.execute(f"GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA {schema} TO {role}")
    cur.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}")
    cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,))
    for (table,) in cur.fetchall():
        cur.execute("SELECT 1 FROM pg_policies WHERE schemaname = %s AND tablename = %s AND policyname = %s",
                    (schema, table, f"{role}_access"))
        if not cur.fetchone():
            cur.execute(f'CREATE POLICY {role}_access ON {schema}."{table}" TO {role} USING (true) WITH CHECK (true)')


def pending(url, schema="context", migrations=None):
    """Ids not yet applied (for doctor). Raises if the database cannot be reached."""
    migrations = all_migrations() if migrations is None else migrations
    with connect(url, dict_rows=False) as conn:
        cur = conn.cursor()
        cur.execute("SELECT to_regclass(%s)", (f"{schema}.schema_migrations",))
        if cur.fetchone()[0] is None:
            return [m.id for m in migrations]
        cur.execute(f"SELECT id FROM {schema}.schema_migrations")
        done = {row[0] for row in cur.fetchall()}
    return [m.id for m in migrations if m.id not in done]
