"""The serve role's front door: tokens, health and the tools, with a fake store and graph."""

import asyncio
from datetime import datetime, timezone

import pytest
from conftest import make_settings
from starlette.testclient import TestClient

from context_engine import server
from context_engine.core.profile import load_profile

PERSON = {"id": "ada", "name": "Ada"}


class FakeStore:
    def __init__(self):
        self.episodes = []

    def person_for_token(self, token):
        return PERSON if token == "good" else None

    def queue_counts(self):
        return {"pending": 1}

    def queue_episode(self, **row):
        self.episodes.append(row)
        return len(self.episodes)

    def groups(self):
        return [{"key": "harbor-books", "name": "Harbor Books", "aliases": ["hb"], "pointers": {"crm": "acct-17"}}]

    def find_group(self, text):
        return self.groups()[0] if text and text.lower() in ("harbor books", "hb", "harbor-books") else None

    def recent_episodes(self, groups, limit):
        return [{"reference_time": datetime(2026, 3, 1, tzinfo=timezone.utc), "kind": "note", "author": "ada",
                 "name": "Harbor Books prefers phone calls", "status": "pending"}]


class FakeMemory:
    async def setup(self):
        pass

    async def close(self):
        pass

    async def recall(self, query, group_ids=None):
        self.asked = (query, group_ids)
        return [{"id": "f1", "fact": "Harbor Books prefers phone calls", "relation": "PREFERS", "status": "current",
                 "true_from": "2026-02-20", "true_until": None, "recorded": "2026-02-21", "check_live": False,
                 "retired_note": None, "sources": [{"kind": "note", "by": "ada", "date": "2026-02-20", "event": 3}]},
                {"id": "f2", "fact": "Waiting on the signed brief", "relation": "WAITING_ON", "status": "current",
                 "true_from": "2026-01-02", "true_until": None, "recorded": "2026-01-02", "check_live": True,
                 "retired_note": None, "sources": []}]

    async def correct(self, fact_id, action, note, person, replacement=None):
        self.corrected = (fact_id, action, note, person, replacement)
        return {"fact": "old fact", "action": action, "replacement_event": 9 if replacement else None}


@pytest.fixture(scope="module")
def app():
    store, memory = FakeStore(), FakeMemory()
    client = TestClient(server.create_app(store, memory, make_settings(), load_profile("examples/agency")))
    with client:
        yield client, store, memory


def as_person(coroutine):
    token = server.person_var.set(PERSON)
    try:
        return asyncio.run(coroutine)
    finally:
        server.person_var.reset(token)


def test_health_needs_no_token_everything_else_does(app):
    client, _, _ = app
    response = client.get("/health")
    assert response.status_code == 200 and response.json() == {"ok": True, "role": "serve", "queue": {"pending": 1}}
    assert client.post("/mcp", json={}).status_code == 401
    assert client.post("/mcp", json={}, headers={"Authorization": "Bearer bad"}).status_code == 401


def test_mcp_lists_the_core_tools_with_the_profiles_wording(app):
    client, _, _ = app
    headers = {"Authorization": "Bearer good", "Accept": "application/json, text/event-stream"}
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert response.status_code == 200
    tools = {t["name"]: t for t in response.json()["result"]["tools"]}
    assert set(tools) == {"recall", "remember", "correct"}
    assert "one client" in tools["recall"]["description"]


def test_recall_shows_facts_sources_and_live_checks(app):
    _, _, memory = app
    text = as_person(server.recall("how is Harbor Books going?", group="hb"))
    assert memory.asked[1] == ["harbor-books"]
    assert "[f1] Harbor Books prefers phone calls" in text
    assert "note by ada on 2026-02-20 [event 3]" in text
    assert "older than 14 days: check live data" in text
    assert '"crm": "acct-17"' in text
    assert "(pending, not yet in the facts above)" in text


def test_remember_is_attributed_redacted_and_unknown_groups_refused(app):
    _, store, _ = app
    as_person(server.remember("Harbor Books wants weekly calls; their key is sk-ant-abcdefghijklmnopqrstu", group="Harbor Books"))
    episode = store.episodes[-1]
    assert (episode["group_id"], episode["author"], episode["trust"], episode["kind"]) == ("harbor-books", "ada", "high", "note")
    assert "sk-ant" not in episode["body"]
    as_person(server.remember("A general lesson", when="2026-01-15"))
    assert store.episodes[-1]["group_id"] == "main"
    assert store.episodes[-1]["reference_time"] == datetime(2026, 1, 15, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="No single client"):
        as_person(server.remember("x", group="Nobody Ltd"))


def test_correct_passes_the_person(app):
    _, _, memory = app
    text = as_person(server.correct("f1", "They switched to email", replacement="Harbor Books prefers email"))
    assert memory.corrected == ("f1", "retire", "They switched to email", "ada", "Harbor Books prefers email")
    assert "event 9" in text


def test_tools_need_a_person():
    with pytest.raises(PermissionError):
        asyncio.run(server.remember("x"))
