import asyncio

from conftest import FakeStore, make_settings

from ai_knowledge_graph.core import health, worker
from ai_knowledge_graph.core.health import Heart, check
from ai_knowledge_graph.core.worker import Worker


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_roles_are_healthy_while_they_beat(tmp_path):
    clock = Clock()
    assert check(tmp_path, clock=clock) == (False, {})
    heart = Heart("worker", tmp_path, clock=clock)
    heart.beat()
    assert check(tmp_path, clock=clock) == (True, {"worker": 0.0})
    clock.t += health.STALE_SECONDS + 1
    ok, ages = check(tmp_path, clock=clock)
    assert not ok and ages["worker"] > health.STALE_SECONDS
    assert check(tmp_path, ["jobs"], clock=clock) == (False, {"jobs": None})
    heart.stop()
    assert check(tmp_path, clock=clock) == (False, {})


def test_database_beats_are_throttled(tmp_path):
    class Beats:
        def __init__(self):
            self.n = 0

        def beat(self, role, instance, detail):
            self.n += 1

    clock, beats = Clock(), Beats()
    heart = Heart("jobs", tmp_path, beats, clock)
    for _ in range(5):
        heart.beat()
    assert beats.n == 1
    clock.t += health.DB_BEAT_SECONDS
    heart.beat()
    assert beats.n == 2


class QueueStore(FakeStore):
    def __init__(self, episodes):
        super().__init__()
        self.queue, self.finished, self.failed = list(episodes), [], []

    def release_interrupted(self):
        return 0

    def claim_episode(self):
        return self.queue.pop(0) if self.queue else None

    def finish_episode(self, episode_id, uuid, i, o):
        self.finished.append(episode_id)

    def fail_episode(self, episode_id, error):
        self.failed.append((episode_id, error))


class FakeMemory:
    async def ingest(self, episode):
        if episode["body"] == "bad":
            raise ValueError("cannot parse")
        return f"uuid-{episode['id']}", 1_000_000, 0


def test_worker_ingests_in_order_records_cost_and_survives_a_bad_event(tmp_path):
    store = QueueStore([{"id": 1, "body": "ok"}, {"id": 2, "body": "bad"}, {"id": 3, "body": "ok"}])
    settings = make_settings(CONTEXT_PRICE_INPUT="1")
    ingester = Worker(store, FakeMemory(), settings, Heart("worker", tmp_path))

    async def go():
        for _ in range(4):
            await ingester.process_one()

    asyncio.run(go())
    assert store.finished == [1, 3] and store.failed[0][0] == 2 and "cannot parse" in store.failed[0][1]
    assert store.spent(source="graph") == 2


def test_worker_waits_when_the_graph_budget_is_spent():
    store = QueueStore([{"id": 1, "body": "ok"}])
    store.add_usage("graph", 0, 0, 3.0)
    assert Worker(store, FakeMemory(), make_settings(CONTEXT_WORKER_DAILY_USD="2")).over_budget()
    assert not Worker(store, FakeMemory(), make_settings()).over_budget()


def test_worker_keeps_beating_while_the_budget_is_spent(monkeypatch):
    monkeypatch.setattr(worker, "FILE_BEAT_SECONDS", 0.01)
    store = QueueStore([{"id": 1, "body": "ok"}])
    store.add_usage("graph", 0, 0, 3.0)

    async def go():
        stop = asyncio.Event()

        class CountingHeart:
            beats = 0

            def beat(self):
                self.beats += 1
                if self.beats == 5:
                    stop.set()

        paused = Worker(store, FakeMemory(), make_settings(CONTEXT_WORKER_DAILY_USD="2"), CountingHeart())
        await asyncio.wait_for(paused.run(stop), timeout=2)

    asyncio.run(go())
    assert store.finished == []
