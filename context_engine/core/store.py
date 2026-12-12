"""Every read and write to the engine's schema. Nothing else in the engine writes SQL against it.

Nothing here deletes. The episodes table is both the record of what was said and the queue the graph
worker reads, in the order things happened.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from contextlib import contextmanager
from datetime import date, datetime, timezone

from .db import connect as db_connect
from .redact import mask_amounts

MAX_ATTEMPTS = 3
RECLAIM_AFTER = "15 minutes"  # an event 'processing' longer than this was abandoned by a stopped worker
_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token():
    return "ctx_" + secrets.token_urlsafe(32)


def _jsonb(value):
    from psycopg.types.json import Jsonb

    return Jsonb(json.loads(json.dumps(value, default=str)))


class Store:
    def __init__(self, url=None, schema=None, connect=None, default_group=None, mask_amounts=False):
        """`url` and `schema` default to the settings'. `connect` replaces the connection (tests)."""
        if url is None or schema is None or default_group is None:
            from ..settings import get_settings

            settings = get_settings()
            url = url or settings.database_url
            schema = schema or settings.db_schema
            default_group = default_group or settings.default_group
        if not re.match(r"^[a-z_][a-z0-9_]{0,62}$", schema):
            raise ValueError(f"bad schema name {schema!r}")
        self._url, self.schema, self._connect = url, schema, connect
        self.default_group = default_group
        self.mask_amounts = mask_amounts

    def connect(self):
        if self._connect:
            return self._connect()
        return db_connect(self._url)

    def t(self, table):
        return f"{self.schema}.{table}"

    def _rows(self, sql, params=()):
        with self.connect() as conn:
            return conn.execute(sql.replace("§", self.schema + "."), params).fetchall()

    def _one(self, sql, params=()):
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    def ping(self):
        return self._one("SELECT 1 AS ok")["ok"] == 1

    @contextmanager
    def lock(self, name):
        """Yields True while this process holds a named lock across the whole database, False if another
        does. Held on its own connection for the duration (use a session-mode connection, not a
        transaction-mode pooler, for DATABASE_URL)."""
        conn = self.connect()
        conn.autocommit = True
        key = f"{self.schema}:{name}"
        try:
            got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok", (key,)).fetchone()["ok"]
            try:
                yield got
            finally:
                if got:
                    conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (key,))
        finally:
            conn.close()

    # ---- people ---------------------------------------------------------------------------------

    def person_for_token(self, token):
        if not token:
            return None
        return self._one("SELECT id, name FROM §people WHERE token_hash = %s AND active", (token_hash(token),))

    def add_person(self, person_id, name):
        """Returns the new token. Only its hash is stored, so this is the one time it can be shown."""
        token = new_token()
        self._rows("INSERT INTO §people (id, name, token_hash) VALUES (%s, %s, %s) RETURNING id",
                   (person_id, name, token_hash(token)))
        return token

    def rotate_token(self, person_id):
        token = new_token()
        row = self._one("UPDATE §people SET token_hash = %s, active = true WHERE id = %s RETURNING id",
                        (token_hash(token), person_id))
        if not row:
            raise KeyError(person_id)
        return token

    def set_person_active(self, person_id, active):
        if not self._one("UPDATE §people SET active = %s WHERE id = %s RETURNING id", (active, person_id)):
            raise KeyError(person_id)

    def people(self):
        return self._rows("SELECT id, name, active, created_at FROM §people ORDER BY id")

    # ---- groups ---------------------------------------------------------------------------------

    def groups(self):
        return self._rows("SELECT * FROM §groups WHERE active ORDER BY key")

    def find_group(self, text):
        """A group by key, name or alias; failing that, by a unique part of its name. None if not exactly one."""
        if not text:
            return None
        needle = text.strip().lower()
        rows = self._rows(
            """SELECT * FROM §groups
               WHERE active AND (lower(key) = %(n)s OR lower(name) = %(n)s
                     OR %(n)s = ANY (SELECT lower(a) FROM unnest(aliases) a))""",
            {"n": needle},
        )
        if len(rows) == 1:
            return rows[0]
        rows = self._rows("SELECT * FROM §groups WHERE active AND lower(name) LIKE %s", ("%" + needle + "%",))
        return rows[0] if len(rows) == 1 else None

    def add_group(self, key, name, aliases=(), pointers=None, by="admin"):
        """Registers a group if it is new. An existing row is left alone, so edits are never overwritten."""
        if not _KEY.match(key):
            raise ValueError("a group key is lower-case letters, digits, '-' or '_'")
        row = self._one(
            """INSERT INTO §groups (key, name, aliases, pointers, updated_by)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING key""",
            (key, name, list(aliases), _jsonb(pointers or {}), by),
        )
        return bool(row)

    def set_group_pointers(self, key, pointers, by="admin"):
        if not self._one("""UPDATE §groups SET pointers = pointers || %s, updated_by = %s, updated_at = now()
                            WHERE key = %s RETURNING key""", (_jsonb(pointers), by, key)):
            raise KeyError(key)

    # ---- episodes -------------------------------------------------------------------------------

    def queue_episode(self, *, kind, author, name, body, source_description, group_id=None, trust="medium",
                      reference_time=None, dedupe_key=None, source=None):
        """Adds an event for the graph worker. Returns its id, or None if the same event was already saved."""
        if self.mask_amounts:
            name, body = mask_amounts(name), mask_amounts(body)
        row = self._one(
            """INSERT INTO §episodes (group_id, kind, trust, author, name, body, source_description, source,
                   reference_time, dedupe_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (dedupe_key) DO NOTHING RETURNING id""",
            (group_id or self.default_group, kind, trust, author, (name or "")[:200], body, source_description, source,
             reference_time or datetime.now(timezone.utc), dedupe_key),
        )
        return row["id"] if row else None

    def claim_episode(self):
        """The oldest waiting event, marked as being processed. Events go into the graph in the order they
        happened. An event left 'processing' by a worker that stopped mid-way is taken again after RECLAIM_AFTER."""
        row = self._one(
            f"""UPDATE §episodes SET status = 'processing', attempts = attempts + 1, claimed_at = now()
               WHERE id = (SELECT id FROM §episodes
                           WHERE status = 'pending'
                              OR (status = 'processing' AND coalesce(claimed_at, created_at) < now() - interval '{RECLAIM_AFTER}')
                           ORDER BY reference_time, id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING *"""
        )
        if row and row["attempts"] > MAX_ATTEMPTS:
            self.fail_episode(row["id"], "abandoned by stopped workers too many times")
            return self.claim_episode()
        return row

    def finish_episode(self, episode_id, graph_uuid, input_tokens, output_tokens):
        self._rows(
            """UPDATE §episodes SET status = 'done', graph_uuid = %s, input_tokens = %s, output_tokens = %s,
                   error = NULL, processed_at = now() WHERE id = %s RETURNING id""",
            (graph_uuid, input_tokens, output_tokens, episode_id),
        )

    def fail_episode(self, episode_id, error):
        self._rows(
            """UPDATE §episodes
               SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'pending' END, error = %s, processed_at = now()
               WHERE id = %s RETURNING id""",
            (MAX_ATTEMPTS, str(error)[:2000], episode_id),
        )

    def release_episode(self, episode_id):
        """Puts a claimed event back without counting the attempt (the worker is pausing, not failing)."""
        self._rows("""UPDATE §episodes SET status = 'pending', attempts = greatest(attempts - 1, 0)
                      WHERE id = %s AND status = 'processing' RETURNING id""", (episode_id,))

    def release_interrupted(self):
        """Events left half-processed by a restart go back in the queue."""
        return len(self._rows("UPDATE §episodes SET status = 'pending' WHERE status = 'processing' RETURNING id"))

    def retry_failed(self):
        return len(self._rows("UPDATE §episodes SET status = 'pending', attempts = 0 WHERE status = 'failed' RETURNING id"))

    def episodes_for_graph(self, graph_uuids):
        if not graph_uuids:
            return {}
        rows = self._rows(
            """SELECT id, graph_uuid, kind, trust, author, name, reference_time, source_description, source
               FROM §episodes WHERE graph_uuid = ANY(%s)""",
            (list(graph_uuids),),
        )
        return {row["graph_uuid"]: row for row in rows}

    def recent_episodes(self, group_ids=None, limit=8):
        if group_ids:
            return self._rows(
                """SELECT id, group_id, kind, trust, author, name, reference_time, status FROM §episodes
                   WHERE group_id = ANY(%s) ORDER BY reference_time DESC, id DESC LIMIT %s""",
                (list(group_ids), limit),
            )
        return self._rows(
            """SELECT id, group_id, kind, trust, author, name, reference_time, status FROM §episodes
               ORDER BY reference_time DESC, id DESC LIMIT %s""",
            (limit,),
        )

    def queue_counts(self):
        return {row["status"]: row["n"] for row in
                self._rows("SELECT status, count(*)::int AS n FROM §episodes GROUP BY status")}

    def usage(self, since):
        """Graph extraction since `since`: events and tokens."""
        return self._one(
            """SELECT count(*)::int AS events, coalesce(sum(input_tokens), 0)::bigint AS input_tokens,
                      coalesce(sum(output_tokens), 0)::bigint AS output_tokens
               FROM §episodes WHERE status = 'done' AND processed_at >= %s""",
            (since,),
        )

    # ---- corrections ----------------------------------------------------------------------------

    def add_correction(self, person, action, note, fact_uuid=None, new_fact=None, episode_id=None):
        return self._one(
            """INSERT INTO §corrections (person, fact_uuid, action, note, new_fact, episode_id)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (person, fact_uuid, action, note, new_fact, episode_id),
        )["id"]

    # ---- connectors -----------------------------------------------------------------------------

    def connector_state(self, connector, account=""):
        return self._one("SELECT * FROM §connector_state WHERE connector = %s AND account = %s", (connector, account))

    def connector_states(self):
        return self._rows("SELECT * FROM §connector_state ORDER BY connector, account")

    def save_cursor(self, connector, account, cursor, items=0, events=0):
        self._rows(
            """INSERT INTO §connector_state (connector, account, cursor, items, events, updated_at)
               VALUES (%s, %s, %s, %s, %s, now())
               ON CONFLICT (connector, account) DO UPDATE SET cursor = EXCLUDED.cursor,
                   items = §connector_state.items + EXCLUDED.items,
                   events = §connector_state.events + EXCLUDED.events, updated_at = now()
               RETURNING connector""",
            (connector, account, _jsonb(cursor), items, events),
        )

    def start_run(self, connector, account="", trigger="once"):
        self._rows(
            """INSERT INTO §connector_state (connector, account, last_run_at) VALUES (%s, %s, now())
               ON CONFLICT (connector, account) DO UPDATE SET last_run_at = now() RETURNING connector""",
            (connector, account),
        )
        return self._one("INSERT INTO §connector_runs (connector, account, trigger) VALUES (%s, %s, %s) RETURNING id",
                         (connector, account, trigger))["id"]

    def finish_run(self, run_id, connector, account, status, items=0, events=0, error=None):
        self._rows(
            """UPDATE §connector_runs SET finished_at = now(), status = %s, items = %s, events = %s, error = %s
               WHERE id = %s RETURNING id""",
            (status, items, events, error[:2000] if error else None, run_id),
        )
        self._rows(
            """UPDATE §connector_state SET last_error = %s,
                   last_ok_at = CASE WHEN %s THEN now() ELSE last_ok_at END
               WHERE connector = %s AND account = %s RETURNING connector""",
            (error[:2000] if error else None, status in ("ok", "partial"), connector, account),
        )

    def last_runs(self, limit=20):
        return self._rows("SELECT * FROM §connector_runs ORDER BY started_at DESC LIMIT %s", (limit,))

    def object_sha(self, path):
        row = self._one("SELECT sha256 FROM §objects WHERE path = %s", (path,))
        return row["sha256"] if row else None

    def save_object(self, connector, path, *, sha256, size, content_type=None, external_id=None, occurred_at=None,
                    attributes=None):
        self._rows(
            """INSERT INTO §objects (connector, path, external_id, content_type, bytes, sha256, occurred_at, attributes)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (path) DO UPDATE SET external_id = EXCLUDED.external_id, content_type = EXCLUDED.content_type,
                   bytes = EXCLUDED.bytes, sha256 = EXCLUDED.sha256, occurred_at = EXCLUDED.occurred_at,
                   attributes = EXCLUDED.attributes, fetched_at = now()
               RETURNING id""",
            (connector, path, external_id, content_type, size, sha256, occurred_at, _jsonb(attributes or {})),
        )

    # ---- spending and heartbeats ----------------------------------------------------------------

    def add_usage(self, source, input_tokens, output_tokens, usd, day=None, calls=1):
        self._rows(
            """INSERT INTO §model_usage (day, source, calls, input_tokens, output_tokens, usd)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (day, source) DO UPDATE SET calls = §model_usage.calls + EXCLUDED.calls,
                   input_tokens = §model_usage.input_tokens + EXCLUDED.input_tokens,
                   output_tokens = §model_usage.output_tokens + EXCLUDED.output_tokens,
                   usd = §model_usage.usd + EXCLUDED.usd
               RETURNING day""",
            (day or datetime.now(timezone.utc).date(), source, calls, input_tokens or 0, output_tokens or 0, usd),
        )

    def spent(self, day=None, source=None, exclude=None):
        """USD spent on `day` (UTC), by one source, or all sources except `exclude`."""
        row = self._one(
            """SELECT coalesce(sum(usd), 0)::float AS usd FROM §model_usage
               WHERE day = %s AND (%s::text IS NULL OR source = %s) AND (%s::text IS NULL OR source <> %s)""",
            (day or datetime.now(timezone.utc).date(), source, source, exclude, exclude),
        )
        return row["usd"]

    def usage_by_source(self, since: date):
        return self._rows(
            """SELECT source, sum(calls)::int AS calls, sum(input_tokens)::bigint AS input_tokens,
                      sum(output_tokens)::bigint AS output_tokens, sum(usd)::float AS usd
               FROM §model_usage WHERE day >= %s GROUP BY source ORDER BY source""", (since,))

    def beat(self, role, instance, detail=None):
        self._rows(
            """INSERT INTO §heartbeats (role, instance, beat_at, detail) VALUES (%s, %s, now(), %s)
               ON CONFLICT (role, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail RETURNING role""",
            (role, instance, _jsonb(detail or {})),
        )

    def heartbeats(self):
        return self._rows("SELECT role, instance, beat_at, detail FROM §heartbeats ORDER BY role, beat_at DESC")
