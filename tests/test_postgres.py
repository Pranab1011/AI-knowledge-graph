"""The schema and the store on a real PostgreSQL. Skipped unless CONTEXT_TEST_ADMIN_URL points at a server
where the test may create and drop its own databases and roles (never production):

    CONTEXT_TEST_ADMIN_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres pytest tests/test_postgres.py
"""

import asyncio
import os
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse

import pytest
from conftest import ROOT, make_settings

ADMIN = os.environ.get("CONTEXT_TEST_ADMIN_URL")
pytestmark = pytest.mark.skipif(not ADMIN, reason="CONTEXT_TEST_ADMIN_URL not set")


def url_for(database, user=None, password=None):
    parts = urlparse(ADMIN)
    user = user or parts.username
    password = password if user != parts.username else parts.password
    auth = user + (f":{password}" if password else "")
    netloc = f"{auth}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    return urlunparse(parts._replace(netloc=netloc, path="/" + database))


def admin_sql(sql, database=None):
    import psycopg

    with psycopg.connect(url_for(database) if database else ADMIN, autocommit=True) as conn:
        conn.execute(sql)


@pytest.fixture(scope="module")
def db():
    """A fresh database where only the engine's own login, owning only its schema, runs the migration."""
    suffix = secrets.token_hex(4)
    name, owner, app, password = f"ce_test_{suffix}", f"ce_owner_{suffix}", f"ce_app_{suffix}", secrets.token_hex(16)
    admin_sql(f"CREATE DATABASE {name}")
    admin_sql(f"CREATE ROLE {owner} LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE")
    admin_sql(f"CREATE ROLE {app} LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE")
    # The engine's login may not create schemas, only work inside the one it is given.
    admin_sql(f"REVOKE CREATE ON DATABASE {name} FROM PUBLIC; REVOKE CREATE ON SCHEMA public FROM PUBLIC; "
              f"CREATE SCHEMA memory AUTHORIZATION {owner};", name)
    owner_url = url_for(name, owner, password)
    env = {**os.environ, "DATABASE_URL": owner_url, "CONTEXT_DB_SCHEMA": "memory", "PYTHONPATH": str(ROOT),
           "CONTEXT_ENV_FILE": "/nonexistent", "CONNECTORS": ""}
    for _ in range(2):  # safe to run twice
        result = subprocess.run([sys.executable, "-m", "context_engine", "migrate", "--grant-to", app], env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    assert "nothing to apply" in result.stdout
    yield {"name": name, "owner_url": owner_url, "app_url": url_for(name, app, password), "app": app}
    admin_sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    admin_sql(f"DROP ROLE IF EXISTS {owner}; DROP ROLE IF EXISTS {app}")


@pytest.fixture(scope="module")
def store(db):
    from context_engine.core.store import Store

    return Store(db["owner_url"], "memory", default_group="main")


def test_migrations_are_recorded_once(db):
    import psycopg

    with psycopg.connect(db["owner_url"]) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM memory.schema_migrations ORDER BY id")]
        rls = conn.execute("SELECT bool_and(relrowsecurity) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                           "WHERE n.nspname = 'memory' AND relkind = 'r'").fetchone()[0]
    assert ids == ["core/001-core.sql", "core/002-connectors.sql"]
    assert rls


def test_a_granted_login_can_write_but_never_delete(db):
    import psycopg

    from context_engine.core.store import Store

    app_store = Store(db["app_url"], "memory", default_group="main")
    assert app_store.queue_episode(kind="note", author="t", name="from app", body="b", source_description="s")
    with psycopg.connect(db["app_url"], autocommit=True) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("DELETE FROM memory.episodes")


def test_people_and_tokens(store):
    token = store.add_person("ada", "Ada Lovelace")
    assert token.startswith("ctx_") and store.person_for_token(token) == {"id": "ada", "name": "Ada Lovelace"}
    new = store.rotate_token("ada")
    assert store.person_for_token(token) is None and store.person_for_token(new)["id"] == "ada"
    store.set_person_active("ada", False)
    assert store.person_for_token(new) is None
    with pytest.raises(KeyError):
        store.rotate_token("nobody")


def test_groups_are_found_every_way(store):
    assert store.add_group("harbor-books", "Harbor Books", ["hb"], {"crm": "acct-17"})
    assert not store.add_group("harbor-books", "Renamed")  # never overwritten
    store.add_group("northwind-clinic", "Northwind Clinic")
    for text in ("harbor-books", "Harbor Books", "HB", "harbor"):
        assert store.find_group(text)["key"] == "harbor-books"
    assert store.find_group("nobody at all") is None
    store.set_group_pointers("harbor-books", {"site": "example.com"})
    assert store.find_group("hb")["pointers"] == {"crm": "acct-17", "site": "example.com"}


def test_episodes_are_deduplicated_and_claimed_in_date_order(store):
    now = datetime.now(timezone.utc)
    late = store.queue_episode(group_id="harbor-books", kind="note", trust="high", author="t", name="late", body="b",
                               source_description="s", reference_time=now, dedupe_key="test:late")
    early = store.queue_episode(group_id="harbor-books", kind="meeting", author="t", name="early", body="b",
                                source_description="s", reference_time=now - timedelta(days=30), dedupe_key="test:early")
    assert store.queue_episode(kind="note", author="t", name="again", body="b", source_description="s",
                               dedupe_key="test:late") is None
    claimed = []
    while (episode := store.claim_episode()) is not None:
        claimed.append(episode["id"])
        if episode["id"] == late:
            store.fail_episode(late, "boom")
        else:
            store.finish_episode(episode["id"], f"uuid-{episode['id']}", 10, 5)
    assert claimed.index(early) < claimed.index(late)
    # A failed event is retried until MAX_ATTEMPTS, then left as failed with its error.
    assert claimed.count(late) == 3
    assert store.queue_counts()["failed"] == 1
    assert store.retry_failed() == 1 and store.queue_counts()["pending"] == 1
    assert store.episodes_for_graph({f"uuid-{early}"})[f"uuid-{early}"]["kind"] == "meeting"


def test_abandoned_events_are_reclaimed(store, db):
    import psycopg

    episode = store.queue_episode(kind="note", author="t", name="abandoned", body="b", source_description="s",
                                  reference_time=datetime(2000, 1, 1, tzinfo=timezone.utc))
    with psycopg.connect(db["owner_url"], autocommit=True) as conn:
        conn.execute("UPDATE memory.episodes SET status = 'processing', claimed_at = now() - interval '1 hour' WHERE id = %s",
                     (episode,))
    assert store.claim_episode()["id"] == episode


def test_bad_values_are_refused_by_the_schema(store):
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        store.queue_episode(group_id="Not A Key", kind="note", author="t", name="x", body="b", source_description="s")
    with pytest.raises(psycopg.errors.CheckViolation):
        store.queue_episode(kind="Bad Kind", author="t", name="x", body="b", source_description="s")


def test_amounts_are_masked_when_the_profile_asks(db):
    from context_engine.core.store import Store

    masking = Store(db["owner_url"], "memory", default_group="main", mask_amounts=True)
    episode_id = masking.queue_episode(kind="note", author="t", name="Fee $500", body="Agreed $500 a month",
                                       source_description="s")
    assert "$500" not in masking._one("SELECT body FROM §episodes WHERE id = %s", (episode_id,))["body"]


def test_spending_heartbeats_and_locks(store):
    store.add_usage("dummy", 100, 10, 0.25)
    store.add_usage("dummy", 100, 10, 0.25)
    store.add_usage("graph", 100, 10, 1.0)
    assert store.spent(source="dummy") == pytest.approx(0.5)
    assert store.spent(exclude="graph") == pytest.approx(0.5)
    assert store.spent() == pytest.approx(1.5)
    store.beat("worker", "box-1", {"x": 1})
    store.beat("worker", "box-1", {"x": 2})
    assert [(b["role"], b["detail"]) for b in store.heartbeats()] == [("worker", {"x": 2})]
    with store.lock("connector:dummy:") as first:
        with store.lock("connector:dummy:") as second:
            assert first and not second
    with store.lock("connector:dummy:") as again:
        assert again


def test_dummy_connector_end_to_end(store, tmp_path):
    from context_engine.connectors import registry
    from context_engine.connectors.config import ConnectorOptions
    from context_engine.connectors.runner import run_connector
    from context_engine.core.storage import LocalStorage

    storage = LocalStorage(tmp_path)
    settings = make_settings(DATABASE_URL="unused", CONTEXT_DB_SCHEMA="memory")

    def run():
        return asyncio.run(run_connector(registry.load("dummy"), ConnectorOptions("dummy", True), store=store,
                                         storage=storage, settings=settings))

    assert run().events == 3 and run().events == 3
    state = store.connector_state("dummy")
    assert state["cursor"] == {"last": 6} and state["events"] == 6 and state["last_ok_at"] is not None
    keys = [r["dedupe_key"] for r in store._rows("SELECT dedupe_key FROM §episodes WHERE source = 'dummy' ORDER BY id")]
    assert keys == [f"dummy:{n}" for n in range(1, 7)]
    assert store.object_sha("dummy/notes/1.json") and len(storage.list("dummy")) == 6
    assert [r["status"] for r in store.last_runs(2)] == ["ok", "ok"]


def test_doctor_sees_the_schema_and_heartbeats(db):
    from context_engine.doctor import Doctor

    settings = make_settings(DATABASE_URL=db["owner_url"], CONTEXT_DB_SCHEMA="memory", STORAGE_BACKEND="none")
    doctor = Doctor(settings).run()
    checks = {(c.section, c.name): c for c in doctor.checks}
    assert checks[("reach", "database")].status == "ok"
    assert ("roles", "worker") in checks
