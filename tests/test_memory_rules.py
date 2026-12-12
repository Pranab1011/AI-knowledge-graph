"""The rules memory applies on top of Graphiti: two searches merged, ageing, sources, UTC dates."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from conftest import make_settings

from context_engine.core.memory import Memory, _utc
from context_engine.core.profile import load_profile

NOW = datetime(2026, 3, 2, tzinfo=timezone.utc)


def edge(uuid, name, fact, valid_days_ago, invalid=False, episodes=("ep1",)):
    valid = NOW - timedelta(days=valid_days_ago)
    return SimpleNamespace(uuid=uuid, name=name, fact=fact, group_id="harbor-books", valid_at=valid, created_at=valid,
                           invalid_at=NOW if invalid else None, expired_at=None, episodes=list(episodes), attributes={})


class FakeStore:
    def episodes_for_graph(self, uuids):
        return {"ep1": {"id": 7, "kind": "note", "author": "ada", "trust": "high", "name": "call notes",
                        "reference_time": NOW - timedelta(days=40), "source": None, "source_description": "note"}}


def memory():
    return Memory(FakeStore(), graphiti=object(), profile=load_profile("default"), settings=make_settings())


def test_current_first_history_added_without_duplicates():
    current = [edge("a", "WORKS_AT", "Lena Park runs Harbor Books", 3)]
    history = [edge("a", "WORKS_AT", "Lena Park runs Harbor Books", 3), edge("b", "HAS_STATUS", "Ads paused", 60, invalid=True)]
    facts = memory().present(current, history, NOW)
    assert [f["id"] for f in facts] == ["a", "b"]
    assert [f["status"] for f in facts] == ["current", "retired"]
    assert facts[1]["true_until"] == "2026-03-02"


def test_old_volatile_facts_ask_for_a_live_check_old_lessons_do_not():
    facts = memory().present([
        edge("s", "NEXT_STEP", "Send the revised proposal", 20),
        edge("t", "NEXT_STEP", "Call on Friday", 2),
        edge("l", "LEARNED", "Weekend campaigns brought no orders", 200),
    ], [], NOW)
    assert {f["id"]: f["check_live"] for f in facts} == {"s": True, "t": False, "l": False}


def test_stale_age_is_a_setting():
    m = Memory(FakeStore(), graphiti=object(), profile=load_profile("default"),
               settings=make_settings(CONTEXT_STALE_AFTER_DAYS="30"))
    assert m.present([edge("s", "NEXT_STEP", "x", 20)], [], NOW)[0]["check_live"] is False


def test_sources_carry_who_and_when():
    fact = memory().present([edge("a", "WORKS_AT", "x", 1)], [], NOW)[0]
    assert fact["sources"][0]["by"] == "ada"
    assert fact["sources"][0]["event"] == 7
    assert fact["sources"][0]["date"] == "2026-01-21"


def test_known_facts_name_who_recorded_them():
    known = edge("k", "CONTACT_FOR", "Lena is the contact", 1, episodes=())
    known.attributes = {"recorded_by": "grace"}
    assert memory().present([known], [], NOW)[0]["sources"] == [{"by": "grace", "kind": "known fact"}]


def test_everything_reaching_the_graph_is_plain_utc():
    local = datetime(2026, 3, 2, 9, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
    assert _utc(local).tzinfo is timezone.utc and _utc(local).hour == 0
    assert _utc(datetime(2026, 1, 1)).tzinfo is timezone.utc
    assert _utc("2026-02-01T10:00:00+05:30").tzinfo is timezone.utc
